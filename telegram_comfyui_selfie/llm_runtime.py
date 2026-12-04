from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from contextlib import AsyncExitStack
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import aiohttp

from .llm_metrics import cache_usage, endpoint_identity, request_observation, token_count
from .http_limits import read_limited_json, read_limited_text, response_limit
from .llm_protocols import native_api_base, native_endpoint, native_headers, native_request, native_response, normalize_llm_protocol
from .model_channels import normalize_channel_proxy
from .model_security import PublicOnlyResolver, validate_public_model_base_url
from .model_thinking import is_kimi_k27_model, normalize_profile_thinking_effort, resolve_thinking_setting


logger = logging.getLogger(__name__)


# 用户级视觉模型三态中的“明确关闭”。空字符串保留为“跟随全局默认”。
VISION_PROFILE_DISABLED_ID = "__disabled__"


def _normalize_openai_api_base(value: Any) -> str:
    """把 OpenAI-compatible Base URL 或完整 chat/completions URL 归一为 API Base。"""
    raw = str(value or "").strip().rstrip("/")
    if not raw:
        return ""
    parsed = urlsplit(raw)
    path = parsed.path.rstrip("/")
    suffix = "/chat/completions"
    if path.lower().endswith(suffix):
        path = path[:-len(suffix)].rstrip("/")
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment)).rstrip("/")


def _openai_chat_completions_url(value: Any) -> str:
    base = _normalize_openai_api_base(value)
    if not base:
        return ""
    parsed = urlsplit(base)
    path = f"{parsed.path.rstrip('/')}/chat/completions"
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment))


def _opencode_session_id(session_id: str) -> str:
    """为 OpenCode Go 端点推导稳定会话 ID（同一会话内恒定，便于路由与提示缓存）。"""
    raw = str(session_id or "").strip() or "task"
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip("-") or "task"
    return f"sucyubot-{cleaned}"


def _opencode_extra_headers(api_base: Any, session_id: str) -> dict[str, str]:
    """OpenCode Go 要求所有请求携带 x-opencode-session 与专属 User-Agent。

    参见 https://opencode.ai/docs/go/：缺少会话头会被拒绝路由
    （"Request is missing x-opencode-session and cannot be routed efficiently"）。
    非 opencode.ai 端点返回空字典，不影响其他提供商。
    """
    try:
        host = (urlsplit(str(api_base or "")).hostname or "").lower()
    except ValueError:
        return {}
    if "opencode.ai" not in host:
        return {}
    return {
        "x-opencode-session": _opencode_session_id(session_id),
        "User-Agent": "SucyuBot/1.0",
    }


def _openai_models_url(value: Any) -> str:
    """从 Base URL 或完整 chat/completions URL 推导标准 models 目录地址。"""
    raw = str(value or "").strip().rstrip("/")
    if not raw:
        return ""
    parsed = urlsplit(raw)
    if parsed.path.rstrip("/").lower().endswith("/models"):
        return raw
    base = _normalize_openai_api_base(raw)
    parsed = urlsplit(base)
    path = f"{parsed.path.rstrip('/')}/models"
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment))


def _model_api_base(value: Any, protocol: str) -> str:
    if protocol == "openai":
        return _normalize_openai_api_base(value)
    return native_api_base(str(value or "").strip(), protocol)


def _model_request_url(resolved: dict[str, Any]) -> str:
    api_base = resolved.get("api_base") or ""
    protocol = resolved.get("protocol") or "openai"
    if protocol == "openai":
        return _openai_chat_completions_url(api_base)
    return native_endpoint(api_base, protocol, resolved.get("model") or "")


def _model_proxy_connector(proxy: str):
    if not proxy:
        return None
    from aiohttp_socks import ProxyConnector

    return ProxyConnector.from_url(normalize_channel_proxy(proxy))


# 单次请求最多声明的上游端点数量，避免 profile 里塞入超长路由串。
MAX_PROVIDER_ROUTE_ENTRIES = 8


def _normalize_provider_route_entries(value: Any) -> list[str]:
    """解析逗号分隔字符串或字符串列表形式的上游端点声明。"""
    if isinstance(value, (list, tuple, set)):
        raw_items = [str(item) for item in value]
    else:
        raw_items = str(value or "").split(",")
    picked: list[str] = []
    for item in raw_items:
        name = item.strip()
        if name and name not in picked:
            picked.append(name)
        if len(picked) >= MAX_PROVIDER_ROUTE_ENTRIES:
            break
    return picked


def _normalize_provider_only(value: Any) -> list[str]:
    """解析 profile 的 provider_only（OpenRouter provider.only 硬白名单）。

    支持逗号分隔字符串与字符串列表，例如 "deepinfra/fp8"。白名单是硬约束：
    名单内端点全部不可用时网关直接报错，不会溢出到其他供应商（实测 OpenRouter
    对 provider.only 的无效名单返回 404，allow_fallbacks=true 也不会救回）。
    想要“优先某供应商但仍可回退”必须用 provider_order。
    """
    return _normalize_provider_route_entries(value)


def _normalize_provider_order(value: Any) -> list[str]:
    """解析 profile 的 provider_order（OpenRouter provider.order 优先顺序）。

    只声明优先级：列表内端点优先，全部不可用（含上游 429）时回退到其他供应商
    （路由请求固定带 allow_fallbacks=true），是 MiMo 等易被单一上游限流模型的推荐用法。
    """
    return _normalize_provider_route_entries(value)


# 思考文本泄漏清洗：只处理显式的思考标签 <thinking>/<reasoning>/<analysis>/<think>。
# （MiniMax 等端点把思考以 <think> 块直接混进 content。）
# 不做关键词启发式判断（如 "we need to"），避免误判正常输出。
_THINKING_TAG_RE = re.compile(
    r"^\s*<(?P<tag>thinking|reasoning|analysis|think)>(?P<body>.*?)</(?P=tag)>\s*",
    flags=re.DOTALL | re.IGNORECASE,
)


def _strip_llm_thinking_prefixes(text: str) -> str:
    """反复剥离开头由思考标签包裹的块，直到没有更多思考文本或文本过短。"""
    stripped = str(text or "").strip()
    for _ in range(8):
        if not stripped or len(stripped) < 40:
            break
        new = _THINKING_TAG_RE.sub("", stripped, count=1).strip()
        if len(new) >= len(stripped):
            break
        stripped = new
    return stripped


def _looks_like_llm_thinking(text: str) -> bool:
    """判断 LLM 输出是否包含思考标签包裹的块（可能是整段思考或混入思考）。

    只按显式思考标签判断，不依赖关键词启发式。
    """
    return bool(re.search(
        r"<(?:thinking|reasoning|analysis|think)>.*?</(?:thinking|reasoning|analysis|think)>",
        str(text or ""),
        flags=re.DOTALL | re.IGNORECASE,
    ))


def _llm_text_value(value: Any) -> str:
    """从常见 OpenAI-compatible 文本 part 中提取可计数字符串。"""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(part for item in value if (part := _llm_text_value(item)))
    if isinstance(value, dict):
        for key in ("text", "content", "summary"):
            if key in value:
                return _llm_text_value(value.get(key))
    return ""


def _inject_profile_extra_prompt(
    messages: list[dict[str, Any]],
    extra_prompt: Any,
) -> list[dict[str, Any]]:
    """把当前 profile 的附加规则放到开场 system 末尾、首轮输入之前。"""
    prompt = str(extra_prompt or "").strip()
    if not prompt:
        return messages
    result = list(messages)
    insert_at = 0
    while insert_at < len(result) and result[insert_at].get("role") == "system":
        insert_at += 1
    result.insert(insert_at, {"role": "system", "content": prompt})
    return result


def llm_message_text_metrics(message: dict[str, Any] | None) -> dict[str, Any]:
    """拆分模型 message 的思考与正式回复，并按 Unicode 字符数统计长度。"""
    message = message if isinstance(message, dict) else {}
    content = _llm_text_value(message.get("content")).strip()
    remaining = content
    thinking_parts: list[str] = []
    for key in ("reasoning_content", "reasoning", "analysis"):
        text = _llm_text_value(message.get(key)).strip()
        if text and text not in thinking_parts:
            thinking_parts.append(text)
    # 部分兼容端点把思考块直接放在 content 开头；只认显式标签，不做关键词猜测。
    for _ in range(8):
        match = _THINKING_TAG_RE.match(remaining)
        if not match:
            break
        text = str(match.group("body") or "").strip()
        if text and text not in thinking_parts:
            thinking_parts.append(text)
        remaining = remaining[match.end():].strip()
    thinking_text = "\n".join(thinking_parts)
    return {
        "reply": remaining,
        "thinking_length": len(thinking_text),
        "reply_length": len(remaining),
        "length_unit": "characters",
    }


# 日志脱敏：vision 请求会把图片编码成 base64 data_url 放进 messages，
# 落盘到 llm_debug.jsonl / 用户 ERROR 日志时会污染日志并放大体积。
# _redact_base64 在序列化前递归扫描，把图片相关内容整体丢弃。
_BASE64_DATA_URL_RE = re.compile(r"data:[^;,]+;base64,[A-Za-z0-9+/=]+")
_BARE_BASE64_RE = re.compile(r"[A-Za-z0-9+/]{256,}={0,2}")

# 所有 LLM 请求的总生成预算下限。Chat Completions 的思考与正文共享 max_tokens，
# 部分兼容端点还会强制思考（关闭参数不生效），小额度会被 reasoning 全部吃光并返回
# 空正文 + finish_reason=length。业务调用传入的小额度只作正文目标，实际请求预算不低于此处。
LLM_MAX_TOKENS_FLOOR = 8192

_SIMPLE_LLM_CACHE_ANCHORS: dict[str, str] = {
    "roleplay-image-plan": (
        "Stable prefix for roleplay-image-plan v1.\n"
        "Task: convert roleplay context into one image plan and return strict JSON only.\n"
        "Output contract: scene, view, aspect_ratio, caption, new_appearance_tags, clothing_off, "
        "character_location, user_location, is_intimate, partner_in_frame, device_in_frame.\n"
        "Stable rules: plan exactly one frozen moment, never a collage or sequence; keep stable "
        "appearance out of scene; use new_appearance_tags only for one-shot clothing/accessory/hair "
        "changes; use clothing_off for removed garments/accessories or explicit nudity; preserve hard "
        "spatial/body constraints; obey the user's explicit camera/composition request for free image "
        "commands; avoid phones, camera UI, chat UI, mirrors, and devices unless the requested view "
        "explicitly requires mirror/device visibility; choose only 2:3 or 3:2 aspect ratio.\n"
        "Dynamic persona, weather, world state, memories, continuity, and the current request appear "
        "after this stable prefix and override only where they provide concrete facts."
    ),
    "translate": (
        "Stable prefix for image tag translation v1.\n"
        "Task: translate the provided scene into concise English image-generation tags while preserving "
        "subject ownership, action direction, camera/view constraints, visible weather/light, and safety "
        "guards. Return prompt text only, not explanations."
    ),
    "image-judge": (
        "Stable prefix for image-judge v1. Decide whether the current roleplay moment benefits from one image. "
        "Return strict JSON only with send, intent, mood, and view. Do not invent a new scene."
    ),
}


class LLMRuntimeMixin:
    """模型 profile 解析、OpenAI-compatible 调用及其用量与调试记录。"""

    @staticmethod
    def _llm_profile_model_name(profile: dict[str, Any], thinking: bool) -> tuple[str, str, str]:
        """按 ref/app.py 的 profile 结构解析思考/非思考模型。"""
        if thinking and profile.get("model_think"):
            return profile.get("model_think") or "", profile.get("base_url") or "", profile.get("api_key") or ""
        if not thinking and profile.get("model_no_think"):
            return (
                profile.get("model_no_think") or "",
                profile.get("base_url_no_think") or profile.get("base_url") or "",
                profile.get("api_key_no_think") or profile.get("api_key") or "",
            )
        return profile.get("model") or profile.get("model_no_think") or profile.get("model_think") or "", profile.get("base_url") or "", profile.get("api_key") or ""

    def _user_id_for_session(self, session_id: str = "") -> str:
        return str(session_id or "").removeprefix("telegram:")

    def _global_model_profiles(self) -> dict[str, dict[str, Any]]:
        profiles = self.config.get("global_model_profiles") or {}
        return profiles if isinstance(profiles, dict) else {}

    def _model_channels(self) -> dict[str, dict[str, Any]]:
        channels = self.config.get("model_channels") or {}
        return channels if isinstance(channels, dict) else {}

    def _user_model_channels(self, user_id: str) -> dict[str, dict[str, Any]]:
        if not user_id:
            return {}
        channels = self.app_store.list_model_channels(user_id) or {}
        return channels if isinstance(channels, dict) else {}

    def _channel_endpoint(self, channel_id: str, user_id: str = "") -> tuple[str, str]:
        """返回渠道的 (base_url, api_key)；用户私有渠道按字段覆盖全局渠道。

        典型 BYOK 用法：用户只为同名渠道填自己的 API Key，Base URL 继续沿用全局值。
        """
        key = str(channel_id or "").strip()
        user_channel = self._user_model_channels(user_id).get(key) or {}
        global_channel = self._model_channels().get(key) or {}
        base_url = ""
        api_key = ""
        for source in (user_channel, global_channel):
            if not isinstance(source, dict):
                continue
            base_url = base_url or str(source.get("base_url") or "").strip()
            api_key = api_key or str(source.get("api_key") or "").strip()
        return base_url, api_key

    def _apply_model_channel(self, profile: dict[str, Any], user_id: str = "") -> dict[str, Any]:
        """profile 声明 channel 时，用渠道的 Base URL 与密钥覆盖自身配置。

        渠道保存的是端点与密钥的单一来源；用户私有渠道优先，缺字段时回落到全局渠道。
        """
        channel_id = str(profile.get("channel") or "").strip()
        if not channel_id:
            return dict(profile)
        base_url, api_key = self._channel_endpoint(channel_id, user_id)
        merged = dict(profile)
        if base_url:
            merged["base_url"] = base_url
            merged["base_url_no_think"] = base_url
        if api_key:
            merged["api_key"] = api_key
            merged["api_key_no_think"] = api_key
        channel = self._model_channels().get(channel_id) or {}
        if channel.get("proxy") and base_url == str(channel.get("base_url") or "").strip():
            merged["_channel_proxy"] = channel["proxy"]
        return merged

    @staticmethod
    def _extract_model_catalog_ids(payload: Any) -> list[str]:
        """兼容 OpenAI data 数组以及常见 models 数组响应。"""
        if isinstance(payload, dict):
            items = payload.get("data")
            if not isinstance(items, list):
                items = payload.get("models")
        else:
            items = payload
        if not isinstance(items, list):
            return []
        model_ids: set[str] = set()
        for item in items[:5000]:
            if isinstance(item, str):
                model_id = item.strip()
            elif isinstance(item, dict):
                model_id = str(item.get("id") or item.get("model") or item.get("name") or "").strip()
            else:
                model_id = ""
            if model_id and len(model_id) <= 512:
                model_ids.add(model_id)
        return sorted(model_ids, key=str.casefold)

    async def _fetch_global_model_catalog_source(
        self,
        session: aiohttp.ClientSession,
        source: dict[str, Any],
    ) -> list[str]:
        protocol = source["protocol"]
        headers = {"Accept": "application/json"}
        if protocol == "openai":
            headers["Authorization"] = f"Bearer {source['api_key']}"
        else:
            headers.update(native_headers(source["api_base"], protocol, source["api_key"]))
        async with AsyncExitStack() as stack:
            if source["proxy"]:
                session = await stack.enter_async_context(aiohttp.ClientSession(
                    connector=_model_proxy_connector(source["proxy"]), timeout=aiohttp.ClientTimeout(total=12),
                ))
            resp = await stack.enter_async_context(session.get(
                source["models_url"],
                headers=headers,
                allow_redirects=False,
            ))
            if resp.status != 200:
                detail = await read_limited_text(
                    resp,
                    response_limit(self.config, "error_text"),
                    label="模型目录错误响应",
                )
                raise RuntimeError(f"HTTP {resp.status}: {detail[:300]}")
            payload = await read_limited_json(
                resp,
                response_limit(self.config, "llm_json"),
                label="模型目录响应",
            )
        ids = self._extract_model_catalog_ids(payload)
        if protocol == "gemini":
            return [model.removeprefix("models/") for model in ids]
        return ids

    def global_model_catalog(self) -> list[dict[str, Any]]:
        """返回启动期发现的全局模型目录副本，禁止暴露任何密钥。"""
        return [
            {
                **dict(item),
                "source_profile_ids": list(item.get("source_profile_ids") or []),
            }
            for item in (getattr(self, "_global_model_catalog", None) or [])
        ]

    async def load_global_model_catalog_once(self) -> list[dict[str, Any]]:
        """服务启动时从已配置的全局端点拉取一次模型目录。"""
        if getattr(self, "_global_model_catalog_loaded", False):
            return self.global_model_catalog()
        self._global_model_catalog_loaded = True
        self._global_model_catalog = []

        sources: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for profile_id, raw_profile in self._global_model_profiles().items():
            profile = raw_profile if isinstance(raw_profile, dict) else {}
            profile = self._apply_model_channel(profile)
            protocol = normalize_llm_protocol(profile.get("protocol"))
            proxy = str(profile.get("_channel_proxy") or "")
            branches = (
                (profile.get("base_url"), profile.get("api_key")),
                (
                    profile.get("base_url_no_think"),
                    profile.get("api_key_no_think") or profile.get("api_key"),
                ),
            )
            for raw_base, api_key in branches:
                api_base = _model_api_base(raw_base, protocol)
                if not api_base or not api_key:
                    continue
                models_url = _openai_models_url(raw_base if protocol == "openai" else api_base)
                source_key = (models_url, str(api_key), protocol, proxy)
                source = sources.setdefault(source_key, {
                    "models_url": models_url,
                    "api_base": api_base,
                    "api_key": str(api_key),
                    "protocol": protocol,
                    "proxy": proxy,
                    "source_profile_ids": [],
                })
                if str(profile_id) not in source["source_profile_ids"]:
                    source["source_profile_ids"].append(str(profile_id))

        if not sources:
            return []

        source_list = list(sources.values())
        timeout = aiohttp.ClientTimeout(total=12)
        try:
            async with aiohttp.ClientSession(
                timeout=timeout,
                headers={"Accept-Encoding": "gzip, deflate"},
            ) as session:
                results = await asyncio.gather(
                    *(self._fetch_global_model_catalog_source(session, source) for source in source_list),
                    return_exceptions=True,
                )
        except Exception as exc:
            logger.warning("启动期模型目录加载失败：%s", exc)
            return []

        catalog_sources: dict[tuple[str, str], set[str]] = {}
        for source, result in zip(source_list, results):
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, Exception):
                logger.warning(
                    "无法从全局模型端点 %s 拉取模型列表（profiles=%s）：%s",
                    source["models_url"],
                    ",".join(source["source_profile_ids"]),
                    result,
                )
                continue
            for model_id in result:
                key = (model_id, source["api_base"])
                catalog_sources.setdefault(key, set()).update(source["source_profile_ids"])

        self._global_model_catalog = [
            {
                "id": model_id,
                "api_base": api_base,
                "source_profile_id": sorted(profile_ids)[0],
                "source_profile_ids": sorted(profile_ids),
            }
            for (model_id, api_base), profile_ids in sorted(
                catalog_sources.items(),
                key=lambda item: (item[0][0].casefold(), item[0][1]),
            )
        ]
        logger.info("启动期模型目录加载完成：%s 个可用模型", len(self._global_model_catalog))
        return self.global_model_catalog()

    def _resolve_llm_profile_entry_details(
        self,
        purpose: str,
        session_id: str = "",
    ) -> tuple[str, dict[str, Any], bool, str, str]:
        """解析当前会话实际使用的 LLM profile。

        chat 使用 chat_profile_id，image/fast 使用 fast_profile_id，vision 使用 vision_profile_id。
        vision 没有用户级显式配置时跟随全局默认；保留值用于明确关闭图片理解链路。
        thinking 优先级：用户显式设置 > 全局默认 > profile thinking_effort > profile disable_thinking；
        用户/全局设置可为布尔或 effort。
        """
        user_id = self._user_id_for_session(session_id)
        settings = self.app_store.get_user_model_settings(user_id) if user_id else {}
        user_profiles = self.app_store.list_model_profiles(user_id) if user_id else {}
        global_profiles = self._global_model_profiles()
        if purpose == "chat":
            profile_id = settings.get("chat_profile_id") or self.config.get("default_chat_model_profile") or ""
        elif purpose == "vision":
            user_vision_profile_id = str(settings.get("vision_profile_id") or "").strip()
            if user_vision_profile_id == VISION_PROFILE_DISABLED_ID:
                return VISION_PROFILE_DISABLED_ID, {}, False, "", ""
            profile_id = user_vision_profile_id or self.config.get("default_vision_model_profile") or ""
        else:
            profile_id = settings.get("fast_profile_id") or self.config.get("default_fast_model_profile") or ""
        profile = user_profiles.get(profile_id) or {}
        profile_scope = "user" if profile else ""
        if not profile:
            profile = global_profiles.get(profile_id) or {}
            profile_scope = "global" if profile else ""
        if purpose == "vision" and not profile:
            return str(profile_id or ""), {}, False, "", ""
        if not profile and global_profiles:
            profile_id, profile = next(iter(global_profiles.items()))
            profile_scope = "global"
        if profile:
            # 渠道端点对全局与私有 profile 同时生效：私有 profile 可引用用户自己
            # 配好密钥的渠道，也允许沿用同名全局渠道。
            profile = self._apply_model_channel(profile, user_id)
        thinking, thinking_effort = self._profile_thinking_resolution(purpose, profile, settings)
        return str(profile_id or ""), dict(profile or {}), thinking, thinking_effort, profile_scope

    def _resolve_llm_profile_entry(
        self,
        purpose: str,
        session_id: str = "",
    ) -> tuple[str, dict[str, Any], bool, str]:
        """兼容既有四元组接口；effort 由详细解析接口供请求层使用。"""
        profile_id, profile, thinking, _, profile_scope = self._resolve_llm_profile_entry_details(
            purpose,
            session_id,
        )
        return profile_id, profile, thinking, profile_scope

    def _profile_thinking_resolution(
        self,
        purpose: str,
        profile: dict[str, Any],
        settings: dict[str, Any],
    ) -> tuple[bool, str]:
        """解析 thinking 开关和 reasoning effort，保留旧开/关配置语义。"""
        if purpose == "chat":
            key = "chat_thinking"
            global_key = "chat_thinking_enabled"
        elif purpose == "vision":
            key = "vision_thinking"
            global_key = "vision_thinking_enabled"
        else:
            key = "fast_thinking"
            global_key = "fast_thinking_enabled"

        disable = profile.get("disable_thinking", self._get_llm_value(purpose, "disable_thinking", False))
        if isinstance(disable, str):
            disable = disable.strip().lower() in ("true", "1", "yes", "on")
        fallback = not bool(disable)

        user_value = settings.get(key)
        if user_value is not None:
            return resolve_thinking_setting(user_value, fallback=fallback)
        global_value = self.config.get(global_key)
        if isinstance(global_value, str):
            global_value = global_value.strip()
        if global_value not in (None, ""):
            return resolve_thinking_setting(global_value, fallback=fallback)
        profile_effort = normalize_profile_thinking_effort(profile.get("thinking_effort"))
        if profile_effort:
            return resolve_thinking_setting(profile_effort, fallback=fallback)
        return fallback, ""

    def _profile_thinking(self, purpose: str, profile: dict[str, Any], settings: dict[str, Any]) -> bool:
        """解析当前 purpose 的 thinking 开关。

        优先级（从高到低）：
        1. 用户显式设置（chat_thinking/fast_thinking/vision_thinking 三态）——前端/角色卡页面可改；
        2. 全局配置默认（chat_thinking_enabled/fast_thinking_enabled/vision_thinking_enabled）——配置文件可改；
        3. profile 的 thinking_effort；
        4. profile 的 disable_thinking。
        """
        return self._profile_thinking_resolution(purpose, profile, settings)[0]

    def _resolve_llm_profile(self, purpose: str, session_id: str = "") -> tuple[str, dict[str, Any], bool]:
        """兼容旧调用者的三元组 profile 解析接口。"""
        profile_id, profile, thinking, _ = self._resolve_llm_profile_entry(purpose, session_id)
        return profile_id, profile, thinking

    def _resolved_llm_config(self, purpose: str, session_id: str = "", disable_thinking: bool | None = None) -> dict[str, Any]:
        profile_id, profile, thinking, thinking_effort, profile_scope = self._resolve_llm_profile_entry_details(
            purpose,
            session_id,
        )
        if disable_thinking is not None:
            # 调用方显式要求关思考（如 checkpoint/dream 等结构化任务），覆盖用户设置。
            thinking = not bool(disable_thinking)
            thinking_effort = ""
        profile_model_hint = profile.get("model_think") or profile.get("model") or ""
        thinking_locked = is_kimi_k27_model(profile_model_hint)
        if thinking_locked:
            # Kimi K2.7 Code 经 Moonshot/OpenCode Go 都只允许思考开启；OpenCode Go
            # 对 reasoning_effort=none 会返回 400，其他兼容档位可原样透传。
            thinking = True
            if thinking_effort == "none":
                thinking_effort = ""
        model, api_base, api_key = self._llm_profile_model_name(profile, thinking)
        protocol = normalize_llm_protocol(profile.get("protocol"))
        if protocol == "openai" and purpose != "vision" and not api_base:
            if profile_scope == "user":
                api_base = "https://api.deepseek.com/v1"
            else:
                api_base = self._get_llm_value(purpose, "api_base", "https://api.deepseek.com/v1") or "https://api.deepseek.com/v1"
        if protocol == "openai" and purpose != "vision" and not api_key and profile_scope != "user":
            api_key = self._get_llm_value(purpose, "api_key", "") or ""
        if protocol == "openai" and purpose != "vision" and not model:
            model = self._get_llm_value(purpose, "model", "deepseek-chat") or "deepseek-chat"
        thinking_control = str(profile.get("thinking_control") or "").strip()
        if not thinking_control:
            # DeepSeek V4 的开关是 thinking.type；自定义 profile 未填写内部兼容字段时
            # 也应使用正确协议，而不是误把 reasoning_effort=none 当关闭指令。
            thinking_control = "param" if "deepseek-v4" in str(model or "").lower() else "model_name"
        return {
            "profile_id": profile_id,
            "profile_scope": profile_scope,
            "profile": profile,
            "thinking": thinking,
            "thinking_effort": thinking_effort,
            "thinking_locked": thinking_locked,
            "api_base": _model_api_base(api_base, protocol),
            "api_key": api_key,
            "protocol": protocol,
            "proxy": str(profile.get("_channel_proxy") or ""),
            "model": model,
            "max_tokens": profile.get("max_tokens") or self._get_llm_value(purpose, "max_tokens", str(LLM_MAX_TOKENS_FLOOR)) or str(LLM_MAX_TOKENS_FLOOR),
            "timeout": profile.get("timeout") or 120,
            "thinking_control": thinking_control,
            "provider_only": profile.get("provider_only") or "",
            "provider_order": profile.get("provider_order") or "",
        }

    def _record_llm_usage_from_response(
        self, data: dict[str, Any], resolved: dict[str, Any], *,
        tag: str = "", purpose: str = "", session_id: str = "",
        request_meta: dict[str, Any] | None = None,
    ):
        """用量只记录供应商已报告的消耗，缓存字段缺失保持未知。"""
        usage = (data.get("usage") or {}) if isinstance(data, dict) else {}
        if not usage:
            return
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
        self.app_store.record_llm_usage(
            profile_id=str(resolved.get("profile_id") or ""),
            profile_scope=str(resolved.get("profile_scope") or ""),
            endpoint=endpoint_identity(_model_request_url(resolved)),
            model=str(resolved.get("model") or ""), purpose=purpose, tag=tag, session_id=session_id,
            prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
            total_tokens=int(usage.get("total_tokens") or (prompt_tokens + completion_tokens)),
            request_meta=request_meta, **cache_usage(usage, prompt_tokens=prompt_tokens),
        )

    @staticmethod
    def _cached_tokens_from_usage(usage: dict[str, Any] | None, *, prompt_tokens: int = 0) -> int:
        """旧调用者的数值兼容入口；统计与界面必须同时消费 cache_reported。"""
        return cache_usage(usage, prompt_tokens=prompt_tokens or None)["cached_tokens"]

    @staticmethod
    def _redact_base64(value: Any) -> Any:
        """递归遍历可序列化结构，把图片相关内容整体丢弃，避免 base64 字节流进入日志。

        处理策略（按优先级）：
        1. OpenAI 多模态消息中的 image_url 元素
           ``{"type": "image_url", "image_url": {...}}`` → 整体替换为 "<image omitted>"；
        2. data URL（``data:<mime>;base64,...``）→ 替换为 "<image omitted>"；
        3. 裸 base64 串（>=256 字符，排除短 hex/hash）→ 替换为 "<base64 omitted>"。
        """
        if isinstance(value, dict):
            if value.get("type") in ("image_url", "image") or "inlineData" in value:
                return "<image omitted>"
            if value.get("type") == "thinking" and "signature" in value:
                value = {k: v for k, v in value.items() if k != "signature"}
            return {k: LLMRuntimeMixin._redact_base64(v) for k, v in value.items()
                    if k not in {"thoughtSignature", "_native_tool_turn"}}
        if isinstance(value, (list, tuple)):
            return [LLMRuntimeMixin._redact_base64(v) for v in value]
        if isinstance(value, str):
            redacted = _BASE64_DATA_URL_RE.sub("<image omitted>", value)
            redacted = _BARE_BASE64_RE.sub("<base64 omitted>", redacted)
            return redacted
        return value

    @staticmethod
    def _json_safe(value: Any) -> Any:
        """把调试数据压成可 JSON 序列化结构，避免日志写入影响主请求。

        会递归脱敏 base64 内容（data URL 与裸 base64 串），防止图片字节流进入日志。
        """
        try:
            cleaned = LLMRuntimeMixin._redact_base64(value)
            return json.loads(json.dumps(cleaned, ensure_ascii=False, default=str))
        except Exception:
            return str(value)

    @staticmethod
    def _llm_usage_debug_summary(data: dict[str, Any] | None) -> dict[str, Any]:
        usage = (data or {}).get("usage") if isinstance(data, dict) else {}
        usage = usage if isinstance(usage, dict) else {}
        prompt_tokens = (token_count(usage.get("prompt_tokens")) or 0)
        completion_tokens = (token_count(usage.get("completion_tokens")) or 0)
        total_tokens = (token_count(usage.get("total_tokens")) or (prompt_tokens + completion_tokens))
        cache = cache_usage(usage, prompt_tokens=prompt_tokens)
        miss_tokens = (token_count(usage.get("prompt_cache_miss_tokens", usage.get("cache_miss_tokens"))) or 0)
        return {
            "raw": dict(usage),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            **cache,
            "cache_miss_tokens": miss_tokens,
            "cache_hit_rate": round(cache["cached_tokens"] / prompt_tokens, 4) if cache["cache_reported"] and prompt_tokens else None,
        }

    @staticmethod
    def _llm_finish_reason(data: dict[str, Any] | None) -> str:
        if not isinstance(data, dict):
            return ""
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            return ""
        choice = choices[0] if isinstance(choices[0], dict) else {}
        return str(choice.get("finish_reason") or "")

    def _llm_debug_log_path(self) -> Path:
        return self._user_log_dir() / "llm_debug.jsonl"

    def _llm_debug_legacy_log_path(self) -> Path:
        return self._user_log_dir() / "llm_debug.json"

    def _remove_llm_debug_legacy_backups(self) -> None:
        """清理旧版迁移备份，避免它们绕过 DEBUG 单历史分片的保留上限。"""
        log_dir = self._user_log_dir()
        try:
            candidates = list(log_dir.glob("llm_debug.legacy*.json"))
        except OSError:
            return
        for path in candidates:
            try:
                path.unlink()
            except OSError:
                logger.debug("remove legacy llm debug backup failed path=%s", path, exc_info=True)

    def _migrate_legacy_llm_debug_log(self) -> None:
        """把旧版分组 JSON 日志一次性迁为按行 JSON，不额外保留重复副本。"""
        path = self._llm_debug_log_path()
        legacy = self._llm_debug_legacy_log_path()
        if path.exists():
            if legacy.exists():
                try:
                    legacy.unlink()
                except OSError:
                    logger.debug("remove superseded legacy llm debug log failed", exc_info=True)
            self._remove_llm_debug_legacy_backups()
            return
        if not legacy.exists():
            self._remove_llm_debug_legacy_backups()
            return
        try:
            data = json.loads(legacy.read_text(encoding="utf-8"))
            grouped = data.get("entries_by_type") if isinstance(data, dict) else {}
            entries = []
            if isinstance(grouped, dict):
                for values in grouped.values():
                    if isinstance(values, list):
                        entries.extend(item for item in values if isinstance(item, dict))
            entries.sort(key=lambda item: (float(item.get("ts") or 0), str(item.get("time") or "")))
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_suffix(path.suffix + ".tmp")
            with temp.open("w", encoding="utf-8", newline="\n") as handle:
                for entry in entries:
                    handle.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
            temp.replace(path)
            legacy.unlink()
            self._remove_llm_debug_legacy_backups()
        except Exception as exc:
            logger.debug("migrate legacy llm debug log failed: %s", exc)

    def _flush_llm_debug(self, *, force: bool = False) -> None:
        pending = getattr(self, "_llm_debug_buffer", [])
        if not pending:
            return
        threshold = int(getattr(self, "_llm_debug_flush_threshold", 10) or 10)
        if not force and len(pending) < threshold:
            return
        batch = list(pending)
        try:
            path = self._llm_debug_log_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            self._migrate_legacy_llm_debug_log()
            self._remove_llm_debug_legacy_backups()
            # 完整 LLM 请求/返回按保留期（debug_log_retention_days，默认 30 天）清理。
            self._rotate_log_file_if_needed(path, retention_days=self._debug_log_retention_days())
            with path.open("a", encoding="utf-8", newline="\n") as handle:
                for entry in batch:
                    handle.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
            del pending[:len(batch)]
        except Exception as exc:
            logger.debug("flush llm debug failed: %s", exc)

    def _record_llm_debug(
        self,
        *,
        purpose: str,
        tag: str,
        session_id: str,
        resolved: dict[str, Any],
        request_url: str,
        request_body: dict[str, Any],
        response: Any,
        status: int | None = None,
        error: str = "",
        request_meta: dict[str, Any] | None = None,
    ) -> None:
        """按 JSONL 追加完整 LLM 请求/返回，读取端按游标分页。"""
        key = f"{purpose or 'unknown'}:{tag or 'untagged'}"
        now = time.time()
        usage_summary = self._llm_usage_debug_summary(response if isinstance(response, dict) else None)
        entry = {
            "ts": now,
            "time": datetime.fromtimestamp(now).isoformat(timespec="seconds"),
            "type": key,
            "purpose": purpose or "",
            "tag": tag or "",
            "session_id": session_id or "",
            "profile_id": str(resolved.get("profile_id") or ""),
            "model": str(resolved.get("model") or ""),
            "thinking": bool(resolved.get("thinking")),
            "status": status,
            "finish_reason": self._llm_finish_reason(response if isinstance(response, dict) else None),
            "completion_tokens": usage_summary.get("completion_tokens", 0),
            "max_tokens": (request_body or {}).get("max_tokens") or (request_body or {}).get("generationConfig", {}).get("maxOutputTokens"),
            "request": {
                "url": request_url,
                "body": self._json_safe(request_body),
            },
            "response": self._json_safe(response),
            "usage": usage_summary,
        }
        if request_meta:
            meta = dict(request_meta)
            meta["finished_at"] = now
            meta["duration_ms"] = round(max(0, now - float(meta["started_at"])) * 1000, 1)
            entry["request_meta"] = meta
            # INFO 只留一行紧凑摘要（关联 ID、端点、模型、用量、耗时），
            # 完整指纹、消息哈希与原始 usage 改走 DEBUG：单条 INFO 日志不再背 2 KB JSON。
            try:
                summary = {
                    "request_id": meta.get("request_id", ""),
                    "attempt": meta.get("attempt", 1),
                    "duration_ms": meta.get("duration_ms", 0),
                    "tag": tag or "-",
                    "purpose": purpose or "-",
                    "model": resolved.get("model") or "-",
                    "profile_id": resolved.get("profile_id") or "-",
                    "profile_scope": resolved.get("profile_scope") or "",
                    "status": status if status is not None else "-",
                    "layout_version": meta.get("layout_version", ""),
                    "endpoint": meta.get("endpoint", ""),
                    "prompt_tokens": usage_summary.get("prompt_tokens", 0),
                    "completion_tokens": usage_summary.get("completion_tokens", 0),
                    "cached_tokens": usage_summary.get("cached_tokens", 0),
                    "cache_reported": usage_summary.get("cache_reported", False),
                    "cache_source": usage_summary.get("cache_source", ""),
                }
                self._ulog(
                    session_id,
                    "LLM_METRICS",
                    " ".join(f"{key}={value}" for key, value in summary.items()),
                )
                # 完整指纹、消息哈希与原始 usage 只进 payload 日志（保留期默认 30 天）。
                payload_log = getattr(self, "_ulog_payload", None)
                if payload_log:
                    payload_log(
                        session_id,
                        "LLM_METRICS",
                        json.dumps(
                            {
                                **meta,
                                "tag": tag,
                                "purpose": purpose,
                                "status": status,
                                "usage": {k: v for k, v in usage_summary.items() if k != "raw"},
                            },
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                    )
            except Exception:
                logger.debug("record LLM metrics failed", exc_info=True)
        if error:
            entry["error"] = error
        self._llm_debug_buffer.append(entry)
        self._flush_llm_debug(force=False)

    def _record_llm_error_log(
        self,
        *,
        session_id: str,
        purpose: str,
        tag: str,
        request_url: str = "",
        request_body: dict[str, Any] | None = None,
        response: Any = None,
        status: int | None = None,
        error: str = "",
    ) -> None:
        """把 LLM 失败摘要写入 INFO；完整请求/返回只存在 DEBUG JSONL。"""
        if not session_id:
            return
        response_data = response if isinstance(response, dict) else None
        usage_summary = self._llm_usage_debug_summary(response_data)
        finish_reason = self._llm_finish_reason(response_data)
        error_text = str(error or "").replace("\r", " ").replace("\n", " ").strip()
        if not error_text:
            error_text = "unknown LLM error"
        parts = [
            "LLM_FAILED",
            f"purpose={purpose or '-'}",
            f"tag={tag or '-'}",
            f"status={status if status is not None else '-'}",
            f"finish_reason={finish_reason or '-'}",
            f"completion_tokens={usage_summary.get('completion_tokens', 0)}",
            f"error={error_text}",
        ]
        response_excerpt = ""
        if isinstance(response, dict) and response.get("text") not in (None, ""):
            response_excerpt = str(response.get("text") or "")
        elif response not in (None, "") and not isinstance(response, dict):
            response_excerpt = str(response)
        response_excerpt = response_excerpt.replace("\r", " ").replace("\n", " ").strip()
        if response_excerpt:
            parts.append(f"response={response_excerpt[:500]}")
        self._ulog(session_id, "ERROR", " ".join(parts))

    def _get_llm_value(self, purpose: str, name: str, default=None):
        prefix = "chat_llm" if purpose == "chat" else "image_llm"
        value = self.config.get(f"{prefix}_{name}")
        if value not in ("", None):
            return value
        legacy_map = {
            "api_base": "llm_api_base",
            "api_key": "llm_api_key",
            "model": "llm_model",
            "max_tokens": "llm_max_tokens",
            "disable_thinking": "llm_disable_thinking",
            "temperature": "llm_temperature_scene",
            "temperature_scene": "llm_temperature_scene",
            "temperature_translate": "llm_temperature_translate",
            "temperature_classify": "llm_temperature_classify",
        }
        legacy_key = legacy_map.get(name)
        if legacy_key:
            legacy_value = self.config.get(legacy_key)
            if legacy_value not in ("", None):
                return legacy_value
        return default

    def _llm_sampling_params_enabled(self) -> bool:
        """是否下发温度、top_p 与重复/存在惩罚等可选采样参数。"""
        value = self.config.get("llm_sampling_params_enabled", True)
        if isinstance(value, str):
            return value.strip().lower() in ("true", "1", "yes", "on", "开启", "启用")
        return bool(value)

    @staticmethod
    def _positive_max_tokens(value: Any, default: int = LLM_MAX_TOKENS_FLOOR) -> int:
        try:
            return max(1, int(value))
        except (TypeError, ValueError):
            return max(1, int(default))

    def _llm_request_max_tokens(self, resolved: dict[str, Any], requested: int | None) -> int:
        """计算 API 的总生成预算。

        Chat Completions 没有“只限制正文、不限制思考”的通用参数；思考与正文共享
        max_tokens，且部分兼容端点会强制思考。业务调用传入的小额度因此只作为正文目标，
        实际请求预算以 LLM_MAX_TOKENS_FLOOR 为下限，思考开启时至少使用模型 Profile 的
        max_tokens，避免思考先耗尽额度而没有正式回答。
        """
        profile_budget = max(
            self._positive_max_tokens(resolved.get("max_tokens"), LLM_MAX_TOKENS_FLOOR),
            LLM_MAX_TOKENS_FLOOR,
        )
        if requested is None:
            return profile_budget
        requested_budget = max(self._positive_max_tokens(requested, profile_budget), LLM_MAX_TOKENS_FLOOR)
        if resolved.get("thinking"):
            return max(requested_budget, profile_budget)
        return requested_budget

    def has_llm_config(self, purpose: str, session_id: str = "") -> bool:
        resolved = self._resolved_llm_config(purpose, session_id)
        if purpose == "vision" or resolved.get("protocol") != "openai":
            return bool(resolved.get("api_key") and resolved.get("api_base") and resolved.get("model"))
        return bool(resolved.get("api_key"))

    @staticmethod
    def _resolved_models_match(first: dict[str, Any], second: dict[str, Any]) -> bool:
        if not (
            first.get("api_key")
            and first.get("api_base")
            and first.get("model")
            and second.get("api_key")
            and second.get("api_base")
            and second.get("model")
        ):
            return False
        return (
            first.get("protocol", "openai"),
            str(first.get("api_base") or "").strip(),
            str(first.get("model") or "").strip(),
        ) == (
            second.get("protocol", "openai"),
            str(second.get("api_base") or "").strip(),
            str(second.get("model") or "").strip(),
        )

    def _chat_uses_native_multimodal(self, session_id: str = "") -> bool:
        """chat 与 vision 指向同一实际模型时，让 chat 直接读取用户图片。"""
        chat = self._resolved_llm_config("chat", session_id)
        vision = self._resolved_llm_config("vision", session_id)
        return self._resolved_models_match(chat, vision)

    @staticmethod
    def _strip_internal_message_fields(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """历史消息上的内部标记（来源 origin、下划线字段）不下发给模型端点。"""
        cleaned: list[dict[str, Any]] = []
        for message in messages:
            if isinstance(message, dict) and any(key == "origin" or str(key).startswith("_") for key in message):
                message = {k: v for k, v in message.items() if k != "origin" and not str(k).startswith("_")}
            cleaned.append(message)
        return cleaned

    @staticmethod
    def _strip_image_content_from_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """移除多模态图片 part，供不支持图片的辅助模型安全复用消息。"""
        cleaned_messages: list[dict[str, Any]] = []
        for message in messages:
            cleaned = dict(message)
            content = cleaned.get("content")
            if isinstance(content, list):
                kept_parts: list[Any] = []
                removed = False
                for part in content:
                    is_image = isinstance(part, dict) and (
                        str(part.get("type") or "").strip().lower() in {"image", "image_url", "input_image"}
                        or "image_url" in part
                    )
                    if is_image:
                        removed = True
                        continue
                    kept_parts.append(part)
                if removed and not kept_parts:
                    kept_parts.append({"type": "text", "text": "[图片内容已从辅助模型上下文移除]"})
                cleaned["content"] = kept_parts
            elif isinstance(content, dict):
                is_image = (
                    str(content.get("type") or "").strip().lower() in {"image", "image_url", "input_image"}
                    or "image_url" in content
                )
                if is_image:
                    cleaned["content"] = "[图片内容已从辅助模型上下文移除]"
            cleaned_messages.append(cleaned)
        return cleaned_messages

    async def _call_llm_messages(
        self,
        messages: list[dict[str, Any]],
        tools=None,
        tool_choice=None,
        tag: str = "",
        temp: float | None = None,
        purpose: str = "image",
        disable_thinking: bool | None = None,
        session_id: str = "",
        sampling: bool = False,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        resolved = self._resolved_llm_config(purpose, session_id, disable_thinking=disable_thinking)
        api_base = resolved["api_base"]
        api_key = resolved["api_key"]
        if not api_key:
            label = "chat model" if purpose == "chat" else ("vision model" if purpose == "vision" else "fast model")
            raise RuntimeError(f"{label} API Key is not configured")
        max_tokens_int = self._llm_request_max_tokens(resolved, max_tokens)
        body = {
            "model": resolved["model"],
            "max_tokens": max_tokens_int,
        }
        sampling_params_enabled = self._llm_sampling_params_enabled()
        if sampling_params_enabled:
            body["temperature"] = (
                float(self._get_llm_value(purpose, "temperature", "0.95"))
                if temp is None
                else temp
            )
        # 采样参数（top_p / 重复惩罚）：仅真实聊天回复链路显式开启。
        # 聊天默认带 top_p（核采样砍掉低概率胡话尾巴）+ frequency_penalty（抗车轱辘复读），
        # 摆脱「温度调高说胡话 / 调低复读」的两难；checkpoint/dream/memory 等结构化低温任务不带。
        if sampling_params_enabled and sampling:
            for _sample_key in ("top_p", "frequency_penalty", "presence_penalty"):
                _sample_raw = self._get_llm_value(purpose, _sample_key, "")
                if _sample_raw in ("", None):
                    continue
                try:
                    body[_sample_key] = float(_sample_raw)
                except (TypeError, ValueError):
                    logger.warning("忽略非法采样参数 %s=%r", _sample_key, _sample_raw)
        if tools is not None:
            body["tools"] = tools
        if tool_choice is not None:
            body["tool_choice"] = tool_choice
        provider_body: dict[str, Any] = {}
        provider_only = _normalize_provider_only(resolved.get("provider_only"))
        if provider_only:
            # OpenRouter 等聚合网关：provider.only 是硬白名单，只允许这些上游端点
            # （如 deepinfra/fp8），名单内端点不可用时不会回退到其他供应商。
            provider_body["only"] = provider_only
        provider_order = _normalize_provider_order(resolved.get("provider_order"))
        if provider_order:
            # provider.order 只声明优先顺序：列表内端点优先，全部不可用（含上游 429）
            # 时回退到其他供应商，避免单一上游限流打断整条链路。
            provider_body["order"] = provider_order
            provider_body["allow_fallbacks"] = True
        if provider_body:
            body["provider"] = provider_body
        request_messages = messages
        if purpose not in {"chat", "vision"}:
            vision_resolved = self._resolved_llm_config("vision", session_id)
            if not self._resolved_models_match(resolved, vision_resolved):
                request_messages = self._strip_image_content_from_messages(messages)
        request_messages = _inject_profile_extra_prompt(
            request_messages,
            (resolved.get("profile") or {}).get("extra_prompt"),
        )
        body["messages"] = self._strip_internal_message_fields(request_messages)
        thinking = bool(resolved.get("thinking"))
        thinking_effort = str(resolved.get("thinking_effort") or "").strip().lower()
        control = str(resolved.get("thinking_control") or "model_name")
        if control in {"param", "param_always"}:
            # thinking 开关与 reasoning effort 是两个独立参数。尤其 effort=none 只代表
            # 本地关闭语义，DeepSeek 等端点必须收到 thinking.type=disabled，不能把
            # 不受支持的 reasoning_effort=none 当成关闭指令。
            body["thinking"] = {"type": "enabled" if thinking else "disabled"}
        elif control == "enable_thinking":
            body["enable_thinking"] = bool(thinking)
        if control == "effort_off" and not thinking:
            # Command Code 的 DeepSeek V4.1 Flash 通过 effort=off 关闭思考。
            body["reasoning_effort"] = "off"
        elif thinking_effort and (thinking or control == "model_name"):
            # OpenAI 原生模型可用 reasoning_effort=none；显式 thinking/enable_thinking
            # 协议则在关闭时只发送关闭参数，开启时再附带实际 effort。
            body["reasoning_effort"] = thinking_effort
        protocol = resolved.get("protocol", "openai")
        request_url = _model_request_url(resolved)
        if not request_url or not resolved["model"]:
            raise RuntimeError("LLM Base URL 与模型名必须配置")
        private_profile = resolved.get("profile_scope") == "user"
        if private_profile:
            try:
                validate_public_model_base_url(api_base)
            except ValueError as exc:
                raise RuntimeError(f"用户模型 Base URL 不安全: {exc}") from exc
        # 长文摘要类任务（角色历史提要等）输出长、且部分聊天模型强制思考，思考与正文
        # 共享生成预算，profile 的默认超时容易不够用。允许调用方按任务放宽本次超时，
        # 只放宽、不收紧，避免个别调用把 profile 配置的长超时改短。
        try:
            timeout_seconds = max(1.0, float(resolved.get("timeout") or 120))
        except (TypeError, ValueError):
            timeout_seconds = 120.0
        if timeout is not None:
            try:
                timeout_seconds = max(timeout_seconds, float(timeout))
            except (TypeError, ValueError):
                logger.warning("忽略非法 timeout 覆盖值 %r", timeout)
        last_error = None
        request_headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept-Encoding": "gzip, deflate",
        }
        tools_for_response = body.get("tools")
        if protocol == "openai":
            request_headers.update(_opencode_extra_headers(api_base, session_id))
        else:
            del request_headers["Authorization"]
            request_headers.update(native_headers(api_base, protocol, api_key))
            body = native_request(body, request_messages, protocol, api_base, thinking, thinking_effort)
        observation = request_observation(body, request_url, request_headers)
        logical_request_id = uuid.uuid4().hex
        for attempt in range(2):
            request_meta = {**observation, "request_id": logical_request_id, "attempt": attempt + 1, "started_at": time.time()}
            connector = (aiohttp.TCPConnector(resolver=PublicOnlyResolver()) if private_profile
                         else _model_proxy_connector(resolved.get("proxy") or ""))
            async with aiohttp.ClientSession(
                trust_env=not private_profile,
                connector=connector,
                timeout=aiohttp.ClientTimeout(total=timeout_seconds),
                headers={"Accept-Encoding": "gzip, deflate"},
            ) as s:
                try:
                    async with s.post(
                        request_url,
                        headers=request_headers,
                        json=body,
                        allow_redirects=False,
                    ) as resp:
                        if resp.status != 200:
                            text = await read_limited_text(
                                resp,
                                response_limit(self.config, "error_text"),
                                label="LLM 错误响应",
                            )
                            self._record_llm_debug(
                                purpose=purpose,
                                tag=tag,
                                session_id=session_id,
                                resolved=resolved,
                                request_url=request_url,
                                request_body=body,
                                request_meta=request_meta,
                                response={"status": resp.status, "text": text},
                                status=resp.status,
                                error=f"LLM request failed: {resp.status}",
                            )
                            self._record_llm_error_log(
                                session_id=session_id,
                                purpose=purpose,
                                tag=tag,
                                request_url=request_url,
                                request_body=body,
                                response={"status": resp.status, "text": text},
                                status=resp.status,
                                error=f"LLM request failed: {resp.status}",
                            )
                            last_error = RuntimeError(f"LLM request failed: {resp.status} {text}")
                            if resp.status == 500 and attempt == 0:
                                logger.warning("LLM request failed with 500, retrying in 1 second...")
                                await asyncio.sleep(1)
                                continue
                            raise last_error
                        data = await read_limited_json(
                            resp,
                            response_limit(self.config, "llm_json"),
                            label="LLM JSON 响应",
                        )
                        if protocol != "openai":
                            data = native_response(data, protocol, resolved["model"], tools_for_response)
                        break
                except asyncio.CancelledError:
                    raise
                except (asyncio.TimeoutError, aiohttp.ClientError, OSError) as exc:
                    if isinstance(exc, asyncio.TimeoutError):
                        transport_error = f"LLM request timed out after {timeout_seconds:g}s"
                    else:
                        detail = str(exc).replace("\r", " ").replace("\n", " ").strip()
                        transport_error = f"LLM network error: {type(exc).__name__}"
                        if detail:
                            transport_error += f": {detail}"
                    self._record_llm_debug(
                        purpose=purpose,
                        tag=tag,
                        session_id=session_id,
                        resolved=resolved,
                        request_url=request_url,
                        request_body=body,
                        request_meta=request_meta,
                        response=None,
                        status=None,
                        error=transport_error,
                    )
                    self._record_llm_error_log(
                        session_id=session_id,
                        purpose=purpose,
                        tag=tag,
                        status=None,
                        error=transport_error,
                    )
                    raise RuntimeError(transport_error) from exc
                except Exception as exc:
                    # 非 200 分支已经完整记录并主动抛出，避免在这里重复写一份。
                    if exc is last_error:
                        raise
                    detail = str(exc).replace("\r", " ").replace("\n", " ").strip()
                    response_error = f"LLM response handling error: {type(exc).__name__}"
                    if detail:
                        response_error += f": {detail}"
                    self._record_llm_debug(
                        purpose=purpose,
                        tag=tag,
                        session_id=session_id,
                        resolved=resolved,
                        request_url=request_url,
                        request_body=body,
                        request_meta=request_meta,
                        response=None,
                        status=None,
                        error=response_error,
                    )
                    self._record_llm_error_log(
                        session_id=session_id,
                        purpose=purpose,
                        tag=tag,
                        status=None,
                        error=response_error,
                    )
                    raise RuntimeError(response_error) from exc
        else:
            raise last_error
        request_meta["finished_at"] = time.time()
        request_meta["duration_ms"] = round(max(0, request_meta["finished_at"] - request_meta["started_at"]) * 1000, 1)
        # 记录 token 消耗（不阻塞主链路，解析失败仅记录日志）。
        try:
            self._record_llm_usage_from_response(data, resolved, tag=tag, purpose=purpose, session_id=session_id, request_meta=request_meta)
        except Exception as exc:
            logger.debug("record llm usage failed: %s", exc)
        self._record_llm_debug(
            purpose=purpose,
            tag=tag,
            session_id=session_id,
            resolved=resolved,
            request_url=request_url,
            request_body=body,
            request_meta=request_meta,
            response=data,
            status=200,
        )
        return data

    async def _call_llm(self, system: str, user: str, temp: float = 0.3, tag: str = "", purpose: str = "image", disable_thinking: bool | None = None, session_id: str = "", max_tokens: int | None = None, timeout: float | None = None, system_tail: str = "") -> str:
        anchor = _SIMPLE_LLM_CACHE_ANCHORS.get(tag or "")
        messages = []
        if anchor:
            messages.append({"role": "system", "content": anchor})
        messages.append({"role": "system", "content": system})
        if system_tail:
            messages.append({"role": "system", "content": system_tail})
        messages.append({"role": "user", "content": user})
        request_max_tokens = max_tokens
        for attempt in range(2):
            data = await self._call_llm_messages(
                messages,
                tag=tag,
                temp=temp,
                purpose=purpose,
                disable_thinking=disable_thinking,
                session_id=session_id,
                max_tokens=request_max_tokens,
                timeout=timeout,
            )
            choice = (data.get("choices") or [{}])[0] if isinstance(data, dict) else {}
            choice = choice if isinstance(choice, dict) else {}
            metrics = llm_message_text_metrics(choice.get("message"))
            text = _strip_llm_thinking_prefixes(str(metrics.get("reply") or ""))
            text = re.sub(r"^```[a-zA-Z]*\n", "", text)
            text = re.sub(r"\n```$", "", text).strip()
            if text:
                return text

            finish_reason = str(choice.get("finish_reason") or "")
            reasoning_len = int(metrics.get("thinking_length") or 0)
            if finish_reason == "length" and attempt == 0:
                resolved = self._resolved_llm_config(
                    purpose,
                    session_id,
                    disable_thinking=disable_thinking,
                )
                current_budget = self._llm_request_max_tokens(resolved, request_max_tokens)
                retry_ceiling = max(current_budget, 32768)
                retry_budget = min(max(current_budget * 2, current_budget + 2048), retry_ceiling)
                if retry_budget > current_budget:
                    logger.warning(
                        "LLM empty response reached max_tokens, retrying tag=%s purpose=%s max_tokens=%s->%s",
                        tag or "-",
                        purpose,
                        current_budget,
                        retry_budget,
                    )
                    request_max_tokens = retry_budget
                    continue

            self._record_llm_error_log(
                session_id=session_id,
                purpose=purpose,
                tag=tag,
                request_body={"messages": messages},
                response=data,
                status=200,
                error=f"LLM returned empty content (finish_reason={finish_reason}, reasoning_len={reasoning_len})",
            )
            if reasoning_len:
                # 思考内容不能当作结果返回：思考模型在总生成预算内只输出了 reasoning，
                # 静默兜底会把思考文本当成正式结果流入下游（如 translate → AnimaFlow tags）。
                raise RuntimeError("LLM 返回空内容（模型仅输出思考、无正式回答）")
            raise RuntimeError("LLM 返回空内容")
        raise RuntimeError("LLM 返回空内容")
