from __future__ import annotations

import asyncio
import copy
import math
from typing import Any

from aiohttp import web

from . import session_schema
from .animaflow_runtime import (
    AnimaFlowError,
    animaflow_enabled,
    configured_animaflow_workflow,
    inspect_animaflow_workflow,
)
from .encounter_runtime import normalize_cross_world_encounter_strength
from .llm_runtime import VISION_PROFILE_DISABLED_ID, _normalize_openai_api_base, _normalize_provider_only, _normalize_provider_order
from .llm_protocols import normalize_llm_protocol
from .model_channels import (
    build_channel_payload,
    normalize_channel_id,
    normalize_profile_channel,
    provider_presets,
)
from .model_security import validate_public_model_base_url
from .model_thinking import is_kimi_k27_model, normalize_profile_thinking_effort, normalize_thinking_setting
from .webui_common import (
    is_admin,
    json_error,
    json_ok,
    parse_bool,
    require_admin,
    service_from,
)


SECRET_KEYS = {
    "telegram_bot_token", "llm_api_key", "chat_llm_api_key", "image_llm_api_key",
    "amap_api_key", "google_places_api_key", "tavily_api_key",
}
MODEL_SECRET_PLACEHOLDER = "********"
MODEL_SECRET_KEYS = {"api_key", "api_key_no_think"}
MODEL_CHANNEL_SECRET_KEYS = ("api_key",)
YAML_ONLY_CONFIG_KEYS = {
    "comfyui_url", "image_backend", "animatool_turbo_steps", "animatool_turbo_cfg",
    "animatool_filename_prefix", "unet_model", "clip_model", "vae_model",
    "turbo_lora_model", "comfyui_workflow_file", "steps", "cfg",
    # 全局模型 profile 与渠道走专用模型接口，避免通用配置表单把嵌套 dict 字符串化。
    "global_model_profiles",
    "model_channels",
    # 基础设施/运维配置，不允许 WebUI 修改
    "long_memory_db_path", "user_log_enabled", "user_log_dir",
    "web_enabled", "web_host", "web_port",
}
NUMERIC_CONFIG_KEYS = {
    "cfg", "default_purity", "height", "life_plan_max_events", "life_plan_max_long",
    "life_plan_max_mid", "timezone_offset", "turbo_strength", "width",
}
NUMERIC_CONFIG_SUFFIXES = (
    "_bytes", "_cfg", "_chars", "_count", "_days", "_hour", "_hours", "_limit",
    "_minutes", "_offset", "_penalty", "_per_type", "_port", "_purity", "_rounds",
    "_seconds", "_steps", "_strength", "_temperature", "_tokens", "_top_p",
)
CONFIG_ORDERED_NUMBER_PAIRS = (
    ("post_chat_push_delay_min_minutes", "post_chat_push_delay_max_minutes"),
    ("checkpoint_soft_limit_chars", "checkpoint_hard_limit_chars"),
    ("world_character_place_strong_hours", "world_character_place_ttl_hours"),
)


def masked_config(service) -> dict[str, Any]:
    values = {}
    secret_present = {}
    for key, value in service.config.items():
        if key in SECRET_KEYS:
            values[key] = ""
            secret_present[key] = bool(value)
        elif key == "global_model_profiles":
            values[key] = mask_model_profiles(value if isinstance(value, dict) else {})
        elif key == "model_channels":
            values[key] = mask_model_channels(value if isinstance(value, dict) else {})
        else:
            values[key] = value
    return {"values": values, "secret_present": secret_present}


def mask_model_profile(profile: dict[str, Any] | None) -> dict[str, Any]:
    data = dict(profile or {})
    for key in MODEL_SECRET_KEYS:
        if key in data:
            data[key] = MODEL_SECRET_PLACEHOLDER if data.get(key) else ""
    return data


def mask_model_profiles(profiles: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(pid): mask_model_profile(profile) for pid, profile in (profiles or {}).items()}


def mask_model_channel(channel: dict[str, Any] | None) -> dict[str, Any]:
    data = dict(channel or {})
    for key in MODEL_CHANNEL_SECRET_KEYS:
        if key in data:
            data[key] = MODEL_SECRET_PLACEHOLDER if data.get(key) else ""
    return data


def mask_model_channels(channels: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(cid): mask_model_channel(channel) for cid, channel in (channels or {}).items()}


def merge_model_profile_secrets(new_profile: dict[str, Any], old_profile: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(new_profile or {})
    old_profile = old_profile or {}
    for key in MODEL_SECRET_KEYS:
        value = merged.get(key)
        if value in ("", None, MODEL_SECRET_PLACEHOLDER):
            if old_profile.get(key):
                merged[key] = old_profile.get(key)
            else:
                merged.pop(key, None)
    return merged


def normalize_profile_provider_routing(payload: dict[str, Any]) -> None:
    """原地规范化 profile 的上游路由字段。

    `provider_only`（硬白名单）与 `provider_order`（优先顺序、允许回退）都写成逗号分隔字符串。
    供应商回退不对外暴露配置：`provider_order` 的请求固定带 allow_fallbacks=true。
    """
    for key, normalizer in (
        ("provider_only", _normalize_provider_only),
        ("provider_order", _normalize_provider_order),
    ):
        entries = normalizer(payload.get(key))
        if entries:
            payload[key] = ",".join(entries)
        else:
            payload.pop(key, None)


def validate_model_profile_thinking(profile: dict[str, Any]) -> None:
    """阻止已知模型保存必然被上游拒绝的思考组合。"""
    if (
        is_kimi_k27_model(profile.get("model_think") or profile.get("model"))
        and normalize_profile_thinking_effort(profile.get("thinking_effort")) == "none"
    ):
        raise ValueError("Kimi K2.7 Code 强制思考，OpenCode Go 不接受 effort=none")


def channel_model_catalog(service, user_id: str = "") -> dict[str, list[str]]:
    """按渠道聚合启动期发现的模型目录，供 WebUI 选定渠道后过滤模型名候选。

    只返回模型 id，不含密钥；渠道的 Base URL 与目录端点匹配时才算该渠道的模型。
    """
    by_base: dict[str, list[str]] = {}
    for item in service.global_model_catalog():
        if not isinstance(item, dict):
            continue
        api_base = _normalize_openai_api_base(item.get("api_base"))
        model_id = str(item.get("id") or "").strip()
        if not api_base or not model_id:
            continue
        bucket = by_base.setdefault(api_base, [])
        if model_id not in bucket:
            bucket.append(model_id)
    global_channels = service._model_channels()
    user_channels = service.app_store.list_model_channels(user_id) if user_id else {}
    catalog: dict[str, list[str]] = {}
    for channel_id in sorted(set(global_channels) | set(user_channels)):
        entry = dict(global_channels.get(channel_id) or {})
        entry.update(user_channels.get(channel_id) or {})
        models = set(by_base.get(_normalize_openai_api_base(entry.get("base_url")), []))
        models.update(
            str(profile["model"]).removeprefix("models/")
            for profile in service._global_model_profiles().values()
            if profile.get("channel") == channel_id and profile.get("model")
        )
        if models:
            catalog[str(channel_id)] = sorted(models, key=str.casefold)
    return catalog


def resolved_model_summary(service, purpose: str, session_id: str) -> dict[str, Any]:
    resolved = service._resolved_llm_config(purpose, session_id)
    disabled = purpose == "vision" and resolved.get("profile_id") == VISION_PROFILE_DISABLED_ID
    return {
        "profile_id": "" if disabled else (resolved.get("profile_id") or ""),
        "model": resolved.get("model") or "",
        "api_base": resolved.get("api_base") or "",
        "protocol": resolved.get("protocol") or "openai",
        "thinking": bool(resolved.get("thinking")),
        "thinking_effort": resolved.get("thinking_effort") or "",
        "thinking_locked": bool(resolved.get("thinking_locked")),
        "configured": service.has_llm_config(purpose, session_id),
        "disabled": disabled,
    }


def cast_config_value(key: str, value, old_value):
    if key == "cross_world_encounter_trigger_strength":
        return normalize_cross_world_encounter_strength(value)
    if key == "cross_world_pairs":
        # WebUI 使用每行一对的文本协议；运行时 `_cross_world_pairs` 统一解析。
        return "" if value is None else str(value)
    if key == "allowed_chat_ids":
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        return [part.strip() for part in str(value).replace("\n", ",").split(",") if part.strip()]
    if isinstance(old_value, bool):
        return parse_bool(value)
    if isinstance(old_value, int) and not isinstance(old_value, bool):
        return int(value)
    if isinstance(old_value, float):
        return float(value)
    if isinstance(old_value, list):
        if isinstance(value, list):
            return value
        return [part.strip() for part in str(value).replace("\n", ",").split(",") if part.strip()]
    return "" if value is None else str(value)


def _is_numeric_config_key(key: str) -> bool:
    if key == "cross_world_encounter_trigger_strength":
        return False
    return (
        key in NUMERIC_CONFIG_KEYS
        or "_temperature_" in key
        or key.endswith(NUMERIC_CONFIG_SUFFIXES)
    )


def _optional_finite_config_number(config: dict[str, Any], key: str) -> float | None:
    value = config.get(key)
    if value in ("", None):
        return None
    if isinstance(value, bool):
        raise ValueError(f"配置字段 {key} 必须是有限数值")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"配置字段 {key} 必须是有限数值") from exc
    if not math.isfinite(number):
        raise ValueError(f"配置字段 {key} 必须是有限数值")
    return number


def validate_config_candidate(config: dict[str, Any]) -> None:
    for key in config:
        if _is_numeric_config_key(str(key)):
            _optional_finite_config_number(config, str(key))
    for lower_key, upper_key in CONFIG_ORDERED_NUMBER_PAIRS:
        lower = _optional_finite_config_number(config, lower_key)
        upper = _optional_finite_config_number(config, upper_key)
        if lower is not None and upper is not None and lower > upper:
            raise ValueError(f"配置字段 {lower_key} 不能大于 {upper_key}")


def prepare_config_candidate(current: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    candidate = copy.deepcopy(current)
    for key, value in values.items():
        if key in YAML_ONLY_CONFIG_KEYS:
            continue
        if key in SECRET_KEYS and value in ("", None):
            continue
        try:
            candidate[key] = cast_config_value(key, value, candidate.get(key))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"配置字段 {key} 的值无效: {exc}") from exc
    validate_config_candidate(candidate)
    return candidate


def config_operation_lock(service) -> asyncio.Lock:
    if hasattr(service, "config_update_lock"):
        return service.config_update_lock()
    lock = getattr(service, "_web_config_update_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        service._web_config_update_lock = lock
    return lock


def _replace_config_sync(service, candidate: dict[str, Any]) -> None:
    if hasattr(service, "replace_config_and_save"):
        service.replace_config_and_save(candidate)
        return
    previous = service.config
    service.config = copy.deepcopy(candidate)
    try:
        service.save_config()
    except Exception:
        service.config = previous
        raise


async def _replace_config(service, candidate: dict[str, Any]) -> None:
    await asyncio.to_thread(_replace_config_sync, service, candidate)


async def api_config(request: web.Request):
    require_admin(request)
    service = service_from(request)
    animaflow: dict[str, Any] | None = None
    if animaflow_enabled(service.config):
        try:
            animaflow = await inspect_animaflow_workflow(
                service,
                configured_animaflow_workflow(service.config),
            )
        except Exception as exc:
            animaflow = {"error": str(exc), "workflows": []}
    return json_ok({"config": masked_config(service), "animaflow": animaflow})


async def api_animaflow_discover(request: web.Request):
    """管理员显式打开开关或切换工作流时强制重新发现 AnimaFlow。"""
    require_admin(request)
    service = service_from(request)
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    workflow = str(payload.get("workflow") or "") if isinstance(payload, dict) else ""
    try:
        state = await inspect_animaflow_workflow(service, workflow, force=True)
    except AnimaFlowError as exc:
        return json_error(str(exc), status=502)
    except Exception as exc:
        return json_error(f"AnimaFlow 检测失败: {exc}", status=502)
    return json_ok({"animaflow": state})


async def api_save_config(request: web.Request):
    require_admin(request)
    service = service_from(request)
    try:
        payload = await request.json()
    except Exception:
        return json_error("请求体不是合法 JSON")
    values = payload.get("values", payload)
    if not isinstance(values, dict):
        return json_error("配置数据格式不正确")
    # 修改全局作息时间或推送频率后，需要重新生成所有会话今天的推送时间列表
    global_schedule_keys = {
        "workday_wake_time", "workday_sleep_time",
        "weekend_wake_time", "weekend_sleep_time",
        "daily_selfie_limit",
    }
    schedule_changed = bool(global_schedule_keys.intersection(values))
    encounter_gate_keys = {
        "cross_world_enabled",
        "cross_world_pairs",
        "cross_world_encounter_cooldown_days",
        "cross_world_encounter_trigger_strength",
    }
    encounter_gate_changed = False
    async with config_operation_lock(service):
        old_enabled = animaflow_enabled(service.config)
        old_workflow = configured_animaflow_workflow(service.config)
        try:
            candidate = prepare_config_candidate(service.config, values)
        except (TypeError, ValueError) as exc:
            return json_error(str(exc))
        encounter_gate_changed = any(
            candidate.get(key) != service.config.get(key)
            for key in encounter_gate_keys
        )
        new_enabled = animaflow_enabled(candidate)
        requested_workflow = configured_animaflow_workflow(candidate)
        workflow_changed = requested_workflow != old_workflow
        # 开关每次由关变开都强制检测目录；更换工作流也必须立即加载其 schema/knowledge 与默认参数。
        if new_enabled and (not old_enabled or workflow_changed):
            try:
                animaflow_state = await inspect_animaflow_workflow(
                    service,
                    requested_workflow,
                    force=True,
                )
            except AnimaFlowError as exc:
                return json_error(str(exc), status=502)
            except Exception as exc:
                return json_error(f"AnimaFlow 检测失败: {exc}", status=502)
            defaults = animaflow_state.get("defaults") if isinstance(animaflow_state, dict) else {}
            cfg_default = defaults.get("cfg") if isinstance(defaults, dict) else None
            steps_default = defaults.get("steps") if isinstance(defaults, dict) else None
            candidate["animaflow_workflow"] = str(animaflow_state.get("selected") or requested_workflow)
            # 少数旧工作流的公开 schema 未给出数值默认值；留空即让 AnimaFlow 使用其真实服务端默认。
            candidate["animaflow_cfg"] = "" if cfg_default is None else str(cfg_default)
            candidate["animaflow_steps"] = "" if steps_default is None else str(int(steps_default))
        try:
            await _replace_config(service, candidate)
        except Exception as exc:
            return json_error(f"配置保存失败: {exc}", status=500)
        if encounter_gate_changed:
            service._encounter_trigger_next_checks = {}
    if schedule_changed:
        for sid in list(service.sessions.keys()):
            try:
                s = service._get_session_state(sid)
                session_schema.set_daily_trigger_date(s, "")
                service._save_session_state(sid, s)
            except Exception:
                pass
    return json_ok({"config": masked_config(service)})


async def api_model_profiles(request: web.Request):
    service = service_from(request)
    user_id = (request.get("web_auth") or {}).get("user_id", "")
    if is_admin(request):
        user_id = request.query.get("user_id") or user_id
    session_id = f"telegram:{user_id}" if user_id and user_id != "admin" else ""
    settings = service.app_store.get_user_model_settings(user_id)
    return json_ok({
        "global_profiles": mask_model_profiles(service._global_model_profiles()),
        # 渠道密钥永远掩码；用户只需知道渠道是否存在、Base URL 与密钥是否已配置。
        "channels": mask_model_channels(service._model_channels()),
        "user_channels": mask_model_channels(service.app_store.list_model_channels(user_id)) if user_id else {},
        "provider_presets": provider_presets(),
        "channel_models": channel_model_catalog(service, user_id),
        "user_profiles": mask_model_profiles(service.app_store.list_model_profiles(user_id)),
        "settings": settings,
        "user_id": user_id,
        "default_chat_model_profile": service.config.get("default_chat_model_profile", ""),
        "default_fast_model_profile": service.config.get("default_fast_model_profile", ""),
        "default_vision_model_profile": service.config.get("default_vision_model_profile", ""),
        "vision_disabled_profile_id": VISION_PROFILE_DISABLED_ID,
        "available_global_models": service.global_model_catalog() if is_admin(request) else [],
        "resolved": {
            "chat": resolved_model_summary(service, "chat", session_id),
            "image": resolved_model_summary(service, "image", session_id),
            "vision": resolved_model_summary(service, "vision", session_id),
        },
    })


async def api_save_model_profile(request: web.Request):
    service = service_from(request)
    user_id = (request.get("web_auth") or {}).get("user_id", "")
    if not user_id:
        return json_error("缺少用户身份", status=403)
    profile_id = request.match_info["profile_id"].strip()
    if not profile_id:
        return json_error("profile_id 不能为空")
    if profile_id == VISION_PROFILE_DISABLED_ID:
        return json_error("该 profile_id 是视觉模型关闭状态的保留值")
    try:
        payload = await request.json()
    except Exception:
        return json_error("请求体不是合法 JSON")
    if not isinstance(payload, dict):
        return json_error("模型配置必须是 JSON 对象")
    try:
        if "thinking_effort" in payload:
            payload["thinking_effort"] = normalize_profile_thinking_effort(payload.get("thinking_effort"))
        if "protocol" in payload:
            payload["protocol"] = normalize_llm_protocol(payload["protocol"])
    except ValueError as exc:
        return json_error(str(exc))
    catalog_source_profile_id = str(payload.pop("_catalog_source_profile_id", "") or "").strip()
    scope_value = payload.pop("_scope", None)
    if scope_value is None:
        scope_value = payload.pop("scope", None)
    if scope_value is None:
        scope_value = request.query.get("scope") or "user"
    scope = str(scope_value or "user").strip().lower()
    if is_admin(request) and request.query.get("user_id"):
        user_id = request.query.get("user_id") or user_id
    if scope == "global":
        require_admin(request)
        async with config_operation_lock(service):
            profiles = copy.deepcopy(service._global_model_profiles())
            current_profile = profiles.get(profile_id) or {}
            merged_payload = copy.deepcopy(current_profile)
            merged_payload.update(payload)
            payload = merge_model_profile_secrets(merged_payload, current_profile)
            try:
                channel_id = normalize_profile_channel(payload.get("channel"))
            except ValueError as exc:
                return json_error(str(exc))
            if channel_id and channel_id not in service._model_channels():
                return json_error(f"渠道 {channel_id} 不存在")
            if channel_id:
                payload["channel"] = channel_id
                # 渠道是端点与密钥的单一来源；profile 不再重复保存，避免换 key 后留下旧值。
                for key in ("base_url", "api_key", "base_url_no_think", "api_key_no_think"):
                    payload.pop(key, None)
            else:
                payload.pop("channel", None)
            normalize_profile_provider_routing(payload)
            try:
                validate_model_profile_thinking(payload)
            except ValueError as exc:
                return json_error(str(exc))
            if not channel_id and not payload.get("api_key") and catalog_source_profile_id:
                source_profile = profiles.get(catalog_source_profile_id) or {}
                requested_base = _normalize_openai_api_base(payload.get("base_url"))
                for base_key, secret_key in (
                    ("base_url", "api_key"),
                    ("base_url_no_think", "api_key_no_think"),
                ):
                    if (
                        requested_base
                        and requested_base == _normalize_openai_api_base(source_profile.get(base_key))
                        and source_profile.get(secret_key)
                    ):
                        payload["api_key"] = source_profile[secret_key]
                        break
            profiles[profile_id] = payload
            candidate = copy.deepcopy(service.config)
            candidate["global_model_profiles"] = profiles
            try:
                validate_config_candidate(candidate)
                await _replace_config(service, candidate)
            except Exception as exc:
                return json_error(f"模型 profile 保存失败: {exc}", status=500)
        return json_ok({"global_profiles": mask_model_profiles(profiles)})
    current = service.app_store.list_model_profiles(user_id).get(profile_id) or {}
    payload = merge_model_profile_secrets(payload, current)
    try:
        channel_id = normalize_profile_channel(payload.get("channel"))
    except ValueError as exc:
        return json_error(str(exc))
    global_channels = service._model_channels()
    user_channels = service.app_store.list_model_channels(user_id)
    if channel_id and channel_id not in global_channels and channel_id not in user_channels:
        return json_error(f"渠道 {channel_id} 不存在")
    if channel_id:
        payload["channel"] = channel_id
        # 渠道是端点与密钥的单一来源，私有 profile 不再重复保存。
        for key in ("base_url", "api_key", "base_url_no_think", "api_key_no_think"):
            payload.pop(key, None)
    else:
        payload.pop("channel", None)
    normalize_profile_provider_routing(payload)
    effective_base_url = str(payload.get("base_url") or "").strip()
    if not effective_base_url and channel_id:
        channel_entry = user_channels.get(channel_id) or global_channels.get(channel_id) or {}
        effective_base_url = str((channel_entry or {}).get("base_url") or "").strip()
    try:
        validate_model_profile_thinking(payload)
        if effective_base_url:
            validate_public_model_base_url(effective_base_url)
        for key in ("base_url", "base_url_no_think"):
            if payload.get(key):
                validate_public_model_base_url(payload[key])
    except ValueError as exc:
        return json_error(str(exc))
    service.app_store.upsert_model_profile(user_id, profile_id, payload)
    return json_ok({"user_profiles": mask_model_profiles(service.app_store.list_model_profiles(user_id))})


async def api_delete_model_profile(request: web.Request):
    service = service_from(request)
    user_id = (request.get("web_auth") or {}).get("user_id", "")
    if is_admin(request) and request.query.get("user_id"):
        user_id = request.query.get("user_id") or user_id
    profile_id = request.match_info["profile_id"].strip()
    scope = str(request.query.get("scope") or "user").lower()
    if scope == "global":
        require_admin(request)
        async with config_operation_lock(service):
            profiles = copy.deepcopy(service._global_model_profiles())
            if profile_id not in profiles:
                return json_error("模型 profile 不存在", status=404)
            profiles.pop(profile_id, None)
            candidate = copy.deepcopy(service.config)
            candidate["global_model_profiles"] = profiles
            try:
                validate_config_candidate(candidate)
                await _replace_config(service, candidate)
            except Exception as exc:
                return json_error(f"模型 profile 删除失败: {exc}", status=500)
        return json_ok({"global_profiles": mask_model_profiles(profiles)})
    if not service.app_store.delete_model_profile(user_id, profile_id):
        return json_error("模型 profile 不存在", status=404)
    return json_ok({"user_profiles": mask_model_profiles(service.app_store.list_model_profiles(user_id))})


async def api_save_model_channel(request: web.Request):
    """新增/修改渠道（端点与密钥的唯一维护入口）。

    scope=global 写配置文件的共享渠道（管理员）；scope=user 写该用户自己的渠道，
    按字段覆盖同名全局渠道，用于用户自备密钥。
    """
    service = service_from(request)
    user_id = (request.get("web_auth") or {}).get("user_id", "")
    try:
        channel_id = normalize_channel_id(request.match_info["channel_id"])
    except ValueError as exc:
        return json_error(str(exc))
    try:
        payload = await request.json()
    except Exception:
        return json_error("请求体不是合法 JSON")
    if not isinstance(payload, dict):
        return json_error("渠道配置必须是 JSON 对象")
    scope_value = payload.pop("_scope", None)
    if scope_value is None:
        scope_value = payload.pop("scope", None)
    if scope_value is None:
        scope_value = request.query.get("scope") or "global"
    scope = str(scope_value or "global").strip().lower()
    if scope == "global":
        require_admin(request)
        async with config_operation_lock(service):
            channels = copy.deepcopy(service._model_channels())
            try:
                channels[channel_id] = build_channel_payload(
                    payload,
                    existing=channels.get(channel_id) or {},
                    channel_id=channel_id,
                )
            except ValueError as exc:
                return json_error(str(exc))
            candidate = copy.deepcopy(service.config)
            candidate["model_channels"] = channels
            try:
                validate_config_candidate(candidate)
                await _replace_config(service, candidate)
            except Exception as exc:
                return json_error(f"渠道保存失败: {exc}", status=500)
        return json_ok({"channels": mask_model_channels(channels)})
    if scope != "user":
        return json_error("scope 只支持 global 与 user")
    if not user_id:
        return json_error("缺少用户身份", status=403)
    if is_admin(request) and request.query.get("user_id"):
        user_id = request.query.get("user_id") or user_id
    user_channels = service.app_store.list_model_channels(user_id)
    global_channel = service._model_channels().get(channel_id) or {}
    # Base URL / 名称可以沿用同名全局渠道，但密钥只用用户自己的，避免把管理员密钥抄进用户行。
    defaults = dict(user_channels.get(channel_id) or {})
    payload.pop("proxy", None)
    defaults.pop("proxy", None)
    for key in ("base_url", "name", "provider"):
        if not defaults.get(key) and isinstance(global_channel, dict) and global_channel.get(key):
            defaults[key] = global_channel[key]
    try:
        channel = build_channel_payload(payload, existing=defaults, channel_id=channel_id)
        validate_public_model_base_url(channel["base_url"])
    except ValueError as exc:
        return json_error(str(exc))
    service.app_store.upsert_model_channel(user_id, channel_id, channel)
    return json_ok({"user_channels": mask_model_channels(service.app_store.list_model_channels(user_id))})


async def api_delete_model_channel(request: web.Request):
    service = service_from(request)
    user_id = (request.get("web_auth") or {}).get("user_id", "")
    channel_id = str(request.match_info["channel_id"] or "").strip()
    scope = str(request.query.get("scope") or "global").strip().lower()
    if scope == "user":
        if is_admin(request) and request.query.get("user_id"):
            user_id = request.query.get("user_id") or user_id
        if not user_id:
            return json_error("缺少用户身份", status=403)
        if not service.app_store.delete_model_channel(user_id, channel_id):
            return json_error("渠道不存在", status=404)
        return json_ok({"user_channels": mask_model_channels(service.app_store.list_model_channels(user_id))})
    if scope != "global":
        return json_error("scope 只支持 global 与 user")
    require_admin(request)
    async with config_operation_lock(service):
        channels = copy.deepcopy(service._model_channels())
        if channel_id not in channels:
            return json_error("渠道不存在", status=404)
        used_by = sorted(
            profile_id
            for profile_id, profile in service._global_model_profiles().items()
            if str((profile or {}).get("channel") or "").strip() == channel_id
        )
        if used_by:
            # 静默删除会让这些模型失去端点与密钥，宁可让管理员先改 profile。
            return json_error(f"渠道仍被这些模型使用：{'、'.join(used_by)}")
        channels.pop(channel_id, None)
        candidate = copy.deepcopy(service.config)
        candidate["model_channels"] = channels
        try:
            validate_config_candidate(candidate)
            await _replace_config(service, candidate)
        except Exception as exc:
            return json_error(f"渠道删除失败: {exc}", status=500)
    return json_ok({"channels": mask_model_channels(channels)})


async def api_update_model_settings(request: web.Request):
    service = service_from(request)
    user_id = (request.get("web_auth") or {}).get("user_id", "")
    if not user_id:
        return json_error("缺少用户身份", status=403)
    if is_admin(request) and request.query.get("user_id"):
        user_id = request.query.get("user_id") or user_id
    try:
        payload = await request.json()
    except Exception:
        return json_error("请求体不是合法 JSON")
    kwargs: dict[str, Any] = {}
    for key in ("chat_profile_id", "fast_profile_id", "vision_profile_id"):
        if key in payload:
            value = str(payload.get(key) or "").strip()
            if value == VISION_PROFILE_DISABLED_ID and key != "vision_profile_id":
                return json_error("关闭状态只适用于视觉模型")
            kwargs[key] = value
    # 三模型 thinking 共用单字段：空=跟随 profile，true/false=旧开关，字符串=effort。
    for key in ("chat_thinking", "fast_thinking", "vision_thinking"):
        if key in payload:
            try:
                kwargs[key] = normalize_thinking_setting(payload.get(key))
            except ValueError as exc:
                return json_error(f"{key} 无效：{exc}")
    settings = service.app_store.update_user_model_settings(user_id, **kwargs)
    return json_ok({"settings": settings})
