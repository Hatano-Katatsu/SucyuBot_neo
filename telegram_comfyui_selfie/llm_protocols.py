from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit


def normalize_llm_protocol(value: Any) -> str:
    protocol = str(value or "openai").strip().lower() or "openai"
    if protocol not in {"openai", "gemini", "anthropic"}:
        raise ValueError("模型协议只支持 openai、gemini 或 anthropic")
    return protocol


def native_api_base(base_url: str, protocol: str) -> str:
    if not base_url:
        return ""
    parsed = urlsplit(base_url)
    path = parsed.path.rstrip("/")
    if protocol == "gemini":
        path = re.sub(r"/models(?:/[^/]+:generateContent)?$", "", path)
        if path.endswith("/v1") and parsed.hostname in {"api.teamorouter.com", "api.teamorouter.ai"}:
            path = path.removesuffix("/v1")
        if not path.endswith(("/v1", "/v1beta")):
            path += "/v1beta"
    else:
        path = path.removesuffix("/messages").removesuffix("/models")
        if not path.endswith("/v1"):
            path += "/v1"
    return urlunsplit(parsed._replace(path=path))


def native_endpoint(api_base: str, protocol: str, model: str = "") -> str:
    if not api_base:
        return ""
    parsed = urlsplit(api_base)
    path = f"/models/{quote(model.removeprefix('models/'), safe='')}:generateContent" if protocol == "gemini" else "/messages"
    return urlunsplit(parsed._replace(path=parsed.path + path))


def native_headers(api_base: str, protocol: str, key: str) -> dict[str, str]:
    host = urlsplit(api_base).hostname
    if protocol == "gemini":
        if host in {"api.teamorouter.com", "api.teamorouter.ai"}:
            return {"Authorization": f"Bearer {key}"}
        return {"x-goog-api-key": key}
    auth = {"Authorization": f"Bearer {key}"} if host == "api.commandcode.ai" else {"x-api-key": key}
    return {**auth, "anthropic-version": "2023-06-01"}


def _content_blocks(content: Any, protocol: str) -> list[dict[str, Any]]:
    parts = content if isinstance(content, list) else [{"type": "text", "text": content}]
    blocks = []
    for part in parts:
        if isinstance(part, str):
            part = {"type": "text", "text": part}
        if part.get("type") == "text" and part.get("text"):
            text = {"text": str(part["text"])}
            blocks.append(text if protocol == "gemini" else {"type": "text", **text})
        elif part.get("type") == "image_url":
            image = part.get("image_url") or {}
            url = image if isinstance(image, str) else image.get("url", "")
            match = re.fullmatch(r"data:(image/[^;,]+);base64,(.+)", url)
            if match:
                mime, data = match.groups()
                if protocol == "gemini":
                    blocks.append({"inlineData": {"mimeType": mime, "data": data}})
                else:
                    blocks.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}})
            elif protocol == "anthropic" and url:
                blocks.append({"type": "image", "source": {"type": "url", "url": url}})
            elif url:
                raise ValueError("Gemini 图片输入需要内嵌的 Base64 图片")
    return blocks


def _object_arguments(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _native_messages(messages: list[dict], protocol: str, model: str, *, mid_system: bool) -> tuple[list[dict], list[dict]]:
    gemini = protocol == "gemini"
    assistant_role, block_key = ("model", "parts") if gemini else ("assistant", "content")
    system: list[dict] = []
    turns: list[dict] = []
    gemini_calls: dict[str, dict] = {}

    def append(role: str, blocks: list[dict]) -> None:
        if not blocks:
            return
        if turns and turns[-1]["role"] == role:
            turns[-1][block_key].extend(blocks)
        else:
            turns.append({"role": role, block_key: list(blocks)})

    for message in messages:
        role = message.get("role")
        content = message.get("content")
        if role == "tool":
            call_id = message.get("tool_call_id", "")
            if gemini:
                call = gemini_calls[call_id]
                result = {"name": call["name"], "response": {"output": content}}
                if call.get("id"):
                    result["id"] = call["id"]
                append("user", [{"functionResponse": result}])
            else:
                append("user", [{"type": "tool_result", "tool_use_id": call_id, "content": str(content or "")}])
            continue
        blocks = _content_blocks(content, protocol)
        if role == "system":
            if not turns:
                system.extend(blocks)
            elif mid_system and turns[-1]["role"] in {"user", "system"}:
                append("system", blocks)
            else:
                # 中间系统记录留在原位置，避免动态尾部重排到稳定前缀。
                append("user", [{**block, "text": f"【应用上下文】\n{block['text']}"} for block in blocks])
            continue
        if role != "assistant":
            append("user", blocks)
            continue
        calls = message.get("tool_calls") or []
        native_turn = message.get("_native_tool_turn") or {}
        if calls and (protocol, model) == (native_turn.get("protocol"), native_turn.get("model")):
            # 原样回送签名及同一模型输出的完整工具调用轮。
            blocks = native_turn["blocks"]
            if gemini:
                native_calls = [part["functionCall"] for part in blocks if "functionCall" in part]
                gemini_calls.update((call["id"], native) for call, native in zip(calls, native_calls))
        else:
            for call in calls:
                function = call["function"]
                value = _object_arguments(function.get("arguments"))
                if gemini:
                    gemini_calls[call["id"]] = {"name": function["name"], "args": value}
                    blocks.append({"functionCall": gemini_calls[call["id"]]})
                else:
                    blocks.append({"type": "tool_use", "id": call["id"], "name": function["name"], "input": value})
        append(assistant_role, blocks)
    return system, turns


def _gemini_thinking(model: str, thinking: bool, effort: str) -> dict[str, Any]:
    config: dict[str, Any] = {"includeThoughts": thinking}
    if "gemini-2.5" in model:
        budgets = {"minimal": 512, "low": 1024, "medium": 4096, "high": 8192, "xhigh": 16384, "max": 24576}
        if not thinking:
            config["thinkingBudget"] = 128 if "pro" in model else 0
        elif effort in budgets:
            config["thinkingBudget"] = budgets[effort]
        return config
    minimum = "minimal" if any(family in model for family in ("3.5-flash-lite", "3.6-flash", "3-flash", "3.1-flash-lite")) else "low"
    maximum = "xhigh" if any(family in model for family in ("4-hydrogen", "4-neon")) else "high"
    levels = {"minimal": minimum, "low": "low", "medium": "high" if "gemini-3-pro" in model else "medium",
              "high": "high", "xhigh": maximum, "max": maximum}
    if not thinking:
        config["thinkingLevel"] = minimum.upper()
    elif effort in levels:
        config["thinkingLevel"] = levels[effort].upper()
    return config


def _anthropic_settings(model: str, body: dict, thinking: bool, effort: str, *, commandcode: bool) -> dict[str, Any]:
    if re.search(r"claude-(?:opus|sonnet|haiku|fable|mythos)-5", model):
        if not thinking and commandcode and "sonnet-5-5" in model:
            # Command Code 当前拒绝 Sonnet 5.5 的 between_tools；禁用参数也会被上游拒绝。
            return {"thinking": {"type": "adaptive"}, "output_config": {"effort": "low"}}
        mode = "adaptive" if thinking else "between_tools" if "sonnet-5-5" in model else "disabled"
        settings = {"thinking": {"type": mode}}
        if thinking and effort:
            settings["output_config"] = {"effort": "low" if effort == "minimal" else effort}
        return settings
    if thinking and effort:
        budgets = {"minimal": 1024, "low": 2048, "medium": 4096, "high": 8192, "xhigh": 16384, "max": 32768}
        return {"thinking": {"type": "enabled", "budget_tokens": min(body["max_tokens"] - 1, budgets[effort])}}
    # 旧模型同时传 temperature 与 top_p 可能被拒绝。
    return {key: body[key] for key in ("temperature", "top_p") if key in body and (key != "top_p" or "temperature" not in body)}


def native_request(body: dict, messages: list[dict], protocol: str, api_base: str, thinking: bool, effort: str) -> dict:
    model = body["model"]
    commandcode = urlsplit(api_base).hostname == "api.commandcode.ai"
    mid_system = protocol == "anthropic" and not commandcode and any(name in model for name in ("sonnet-5-5", "haiku-5-5"))
    system, turns = _native_messages(messages, protocol, model, mid_system=mid_system)
    tools = body.get("tools")
    choice = body.get("tool_choice")
    if tools is None:
        for message in reversed(messages):
            native = message.get("_native_tool_turn") or {}
            if message.get("tool_calls") and (protocol, model) == (native.get("protocol"), native.get("model")):
                tools = native.get("tools")
                choice = "none"
                break
    functions = [tool["function"] for tool in (tools or []) if tool.get("type") == "function"]
    if protocol == "gemini":
        generation = {"maxOutputTokens": body["max_tokens"], "thinkingConfig": _gemini_thinking(model, thinking, effort)}
        for source, target in (("temperature", "temperature"), ("top_p", "topP")):
            if source in body:
                generation[target] = body[source]
        payload = {"contents": turns, "generationConfig": generation}
        if system:
            payload["systemInstruction"] = {"parts": system}
        if functions:
            payload["tools"] = [{"functionDeclarations": [
                {"name": fn["name"], "description": fn.get("description", ""), "parametersJsonSchema": fn.get("parameters", {})}
                for fn in functions
            ]}]
            if choice in ("auto", "none", "required"):
                mode = {"auto": "AUTO", "none": "NONE", "required": "ANY"}[choice]
                payload["toolConfig"] = {"functionCallingConfig": {"mode": mode}}
        return payload
    payload = {"model": model, "max_tokens": body["max_tokens"], "messages": turns,
               **_anthropic_settings(model, body, thinking, effort, commandcode=commandcode)}
    if system:
        payload["system"] = system
    if functions:
        payload["tools"] = [
            {"name": fn["name"], "description": fn.get("description", ""), "input_schema": fn.get("parameters", {"type": "object"})}
            for fn in functions
        ]
        if choice in ("auto", "none", "required"):
            payload["tool_choice"] = {"type": "any" if choice == "required" else choice}
    return payload


def _native_usage(raw: dict, protocol: str) -> dict[str, Any]:
    if not raw:
        return {}
    if protocol == "gemini":
        prompt = raw.get("promptTokenCount") or 0
        reasoning = raw.get("thoughtsTokenCount") or 0
        completion = (raw.get("candidatesTokenCount") or 0) + reasoning
        usage = {"prompt_tokens": prompt, "completion_tokens": completion,
                 "total_tokens": raw.get("totalTokenCount") or prompt + completion}
        if "thoughtsTokenCount" in raw:
            usage["completion_tokens_details"] = {"reasoning_tokens": reasoning}
        cached_key = "cachedContentTokenCount"
    else:
        cached_key = "cache_read_input_tokens"
        prompt = sum(raw.get(key) or 0 for key in ("input_tokens", "cache_creation_input_tokens", cached_key))
        completion = raw.get("output_tokens") or 0
        usage = {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}
    if raw.get(cached_key) is not None:
        usage["prompt_tokens_details"] = {"cached_tokens": raw[cached_key]}
    return usage


def native_response(data: dict, protocol: str, model: str, tools: list | None) -> dict:
    gemini = protocol == "gemini"
    if gemini:
        candidate = (data.get("candidates") or [{}])[0]
        blocks = (candidate.get("content") or {}).get("parts") or []
        reason = candidate.get("finishReason") or (data.get("promptFeedback") or {}).get("blockReason")
        finish = {"STOP": "stop", "MAX_TOKENS": "length", "SAFETY": "content_filter"}.get(reason, reason)
    else:
        blocks = data.get("content") or []
        reason = data.get("stop_reason")
        finish = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length", "tool_use": "tool_calls"}.get(reason, reason)
    text, thoughts, calls = [], [], []
    for index, block in enumerate(blocks):
        function = block.get("functionCall") if gemini else (block if block.get("type") == "tool_use" else None)
        if function:
            calls.append({"id": function.get("id") or f"call_{index}", "type": "function", "function": {
                "name": function["name"], "arguments": json.dumps(function.get("args" if gemini else "input") or {}, ensure_ascii=False),
            }})
        elif gemini and block.get("thought"):
            thoughts.append(block.get("text") or "")
        elif not gemini and block.get("type") == "thinking":
            thoughts.append(block.get("thinking") or "")
        elif "text" in block:
            text.append(block["text"])
    message: dict[str, Any] = {"role": "assistant", "content": "".join(text)}
    if thoughts:
        message["reasoning_content"] = "\n".join(thoughts)
    if calls:
        message["tool_calls"] = calls
        message["_native_tool_turn"] = {"protocol": protocol, "model": model, "blocks": blocks, "tools": tools}
        if gemini and finish == "stop":
            finish = "tool_calls"
    return {"choices": [{"message": message, "finish_reason": finish}],
            "usage": _native_usage(data.get("usageMetadata" if gemini else "usage") or {}, protocol)}
