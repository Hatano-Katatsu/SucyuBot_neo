from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

# 渠道（模型端点）与供应商预设的单一来源。
# 渠道把 base_url / api_key 从每个模型 profile 里抽出来，管理员改一次即可让挂在该
# 渠道下的所有模型同时换 key 或换网关；profile 只保留 channel + model。
MODEL_PROVIDER_PRESETS: tuple[dict[str, str], ...] = (
    {"id": "commandcode", "name": "CommandCode", "base_url": "https://api.commandcode.ai/provider/v1"},
    {"id": "teamorouter", "name": "TeamoRouter", "base_url": "https://api.teamorouter.com/v1beta"},
    {"id": "openrouter", "name": "OpenRouter", "base_url": "https://openrouter.ai/api/v1"},
    {"id": "deepseek", "name": "DeepSeek", "base_url": "https://api.deepseek.com"},
    {"id": "opencode", "name": "OpenCode Go", "base_url": "https://opencode.ai/zen/go/v1"},
    {"id": "moonshot", "name": "Moonshot", "base_url": "https://api.moonshot.cn/v1"},
    {"id": "zhipu", "name": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4"},
    {"id": "siliconflow", "name": "SiliconFlow", "base_url": "https://api.siliconflow.cn/v1"},
    {"id": "openai", "name": "OpenAI", "base_url": "https://api.openai.com/v1"},
    {"id": "custom", "name": "自定义", "base_url": ""},
)

PROVIDER_CUSTOM_ID = "custom"

_CHANNEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

MAX_CHANNEL_ID_LENGTH = 64
MAX_CHANNEL_NAME_LENGTH = 64
MAX_CHANNEL_BASE_URL_LENGTH = 2048
MAX_CHANNEL_API_KEY_LENGTH = 512
MAX_PROFILE_CHANNEL_REFERENCES = 200


def provider_presets() -> list[dict[str, str]]:
    """返回供应商预设副本，供 WebUI 渲染下拉框。"""
    return [dict(item) for item in MODEL_PROVIDER_PRESETS]


def find_provider_preset(provider_id: Any) -> dict[str, str] | None:
    key = str(provider_id or "").strip().lower()
    if not key:
        return None
    for item in MODEL_PROVIDER_PRESETS:
        if item["id"] == key:
            return dict(item)
    return None


def normalize_channel_id(value: Any) -> str:
    channel_id = str(value or "").strip()
    if not channel_id:
        raise ValueError("渠道 ID 不能为空")
    if len(channel_id) > MAX_CHANNEL_ID_LENGTH:
        raise ValueError(f"渠道 ID 不能超过 {MAX_CHANNEL_ID_LENGTH} 个字符")
    if not _CHANNEL_ID_RE.match(channel_id):
        raise ValueError("渠道 ID 只能包含字母、数字、点、下划线和短横线，且以字母或数字开头")
    return channel_id


def normalize_channel_name(value: Any, *, fallback: str = "") -> str:
    name = str(value or "").strip() or str(fallback or "").strip()
    if len(name) > MAX_CHANNEL_NAME_LENGTH:
        raise ValueError(f"渠道名称不能超过 {MAX_CHANNEL_NAME_LENGTH} 个字符")
    return name


def normalize_channel_provider(value: Any) -> str:
    provider = str(value or "").strip().lower()
    if not provider:
        return ""
    if find_provider_preset(provider) is None:
        raise ValueError(f"未知的供应商预设：{provider}")
    return provider


def normalize_channel_base_url(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        raise ValueError("渠道 Base URL 不能为空")
    if len(raw) > MAX_CHANNEL_BASE_URL_LENGTH:
        raise ValueError(f"渠道 Base URL 不能超过 {MAX_CHANNEL_BASE_URL_LENGTH} 个字符")
    parsed = urlsplit(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("渠道 Base URL 必须是 http/https 绝对地址")
    return raw


def normalize_channel_api_key(value: Any) -> str:
    key = str(value or "").strip()
    if len(key) > MAX_CHANNEL_API_KEY_LENGTH:
        raise ValueError(f"渠道 API Key 不能超过 {MAX_CHANNEL_API_KEY_LENGTH} 个字符")
    return key


def normalize_channel_proxy(value: Any) -> str:
    proxy = str(value or "").strip()
    if proxy:
        parsed = urlsplit(proxy)
        if (parsed.scheme not in {"socks5", "socks4"} or not parsed.hostname or not parsed.port
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            raise ValueError("渠道代理须为 socks5://主机:端口 或 socks4://主机:端口")
    return proxy


def build_channel_payload(
    payload: dict[str, Any] | None,
    *,
    existing: dict[str, Any] | None = None,
    channel_id: str = "",
) -> dict[str, Any]:
    """把 WebUI 提交的渠道表单规范化为可写入配置的字典。

    api_key 允许为空：留空表示保留旧密钥，新建时为未配置。
    """
    data = payload if isinstance(payload, dict) else {}
    previous = existing if isinstance(existing, dict) else {}
    provider = normalize_channel_provider(data.get("provider"))
    preset = find_provider_preset(provider) if provider else None
    fallback_name = (preset or {}).get("name") or channel_id
    base_url_raw = data.get("base_url")
    if base_url_raw in (None, "") and provider:
        base_url_raw = (preset or {}).get("base_url") or ""
    if base_url_raw in (None, "") and previous.get("base_url"):
        base_url_raw = previous.get("base_url")
    api_key_raw = data.get("api_key")
    if api_key_raw in (None, "", "********"):
        api_key_raw = previous.get("api_key") or ""
    channel = {
        "name": normalize_channel_name(data.get("name"), fallback=fallback_name),
        "provider": provider,
        "base_url": normalize_channel_base_url(base_url_raw),
        "api_key": normalize_channel_api_key(api_key_raw),
    }
    proxy = normalize_channel_proxy(data.get("proxy", previous.get("proxy")))
    if proxy:
        channel["proxy"] = proxy
    return channel


def normalize_profile_channel(value: Any) -> str:
    """profile 的 channel 字段；空值表示该 profile 自带 base_url/api_key。"""
    channel = str(value or "").strip()
    if not channel:
        return ""
    return normalize_channel_id(channel)
