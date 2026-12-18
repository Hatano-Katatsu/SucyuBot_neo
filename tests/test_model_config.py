from __future__ import annotations

import asyncio
import copy
import json
import os
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from tests.support import ServiceFixtureMixin, make_project_temp_dir


class JsonRequest(dict):
    def __init__(
        self,
        service,
        payload: dict,
        *,
        match_info: dict | None = None,
        query: dict | None = None,
        web_auth: dict | None = None,
    ):
        super().__init__(web_auth=web_auth or {"role": "admin", "user_id": "admin", "token": "test"})
        self.app = {"service": service}
        self.match_info = match_info or {}
        self.query = query or {}
        self._payload = payload

    async def json(self):
        return copy.deepcopy(self._payload)


class LlmPromptCompareScriptTestCase(unittest.TestCase):
    """LLM prompt 比对脚本测试。"""

    def test_compare_entries_reports_prefix_and_non_prefix_same_messages(self):
        from scripts.compare_llm_chat_prompts import build_entry_view, compare_entries

        def entry(messages):
            return {
                "session_id": "telegram:1",
                "time": "2026-06-26T10:00:00",
                "ts": 1,
                "request": {
                    "body": {
                        "model": "m",
                        "temperature": 0.7,
                        "tools": [{"type": "function", "function": {"name": "tool_a"}}],
                        "tool_choice": "auto",
                        "messages": messages,
                    }
                },
                "usage": {"prompt_tokens": 1000, "cached_tokens": 500},
            }

        old = build_entry_view(0, entry([
            {"role": "system", "content": "stable-a"},
            {"role": "system", "content": "stable-b"},
            {"role": "user", "content": "old-only"},
            {"role": "assistant", "content": "same-after-diff"},
        ]))
        new = build_entry_view(1, entry([
            {"role": "system", "content": "stable-a"},
            {"role": "system", "content": "stable-b"},
            {"role": "user", "content": "new-only"},
            {"role": "assistant", "content": "same-after-diff"},
            {"role": "user", "content": "append"},
        ]))

        comparison = compare_entries(old, new)

        self.assertTrue(comparison.prompt_changed)
        self.assertEqual(comparison.common_prefix_messages, 2)
        self.assertGreater(comparison.common_prefix_chars, 0)
        self.assertEqual(comparison.non_prefix_common_messages, 1)
        self.assertEqual(comparison.non_prefix_lcs_messages, 1)
        self.assertEqual(comparison.same_index_after_prefix, [3])
        self.assertTrue(comparison.prompt_components_same["tools"])
        self.assertFalse(comparison.prompt_components_same["messages"])
        self.assertTrue(comparison.settings_same)

    def test_compare_entries_prefix_uses_request_key_order(self):
        """前缀字符数必须基于真实请求键序，语义相等判断不受键序影响。"""
        from scripts.compare_llm_chat_prompts import build_entry_view, compare_entries

        def entry(messages):
            return {
                "session_id": "telegram:1",
                "time": "2026-06-26T10:00:00",
                "ts": 1,
                "request": {"body": {"messages": messages}},
                "usage": {},
            }

        old = build_entry_view(0, entry([{"role": "system", "content": "stable"}]))
        # 语义相同但键插入顺序不同：真实请求字节序在第一个键处即分岔。
        new = build_entry_view(1, entry([{"content": "stable", "role": "system"}]))

        comparison = compare_entries(old, new)

        self.assertFalse(comparison.prompt_changed)
        self.assertEqual(comparison.common_prefix_messages, 1)
        self.assertEqual(comparison.common_prefix_chars, len('{"messages":[{"'))
        self.assertLess(comparison.common_prefix_char_rate, 1.0)

        same_order = build_entry_view(2, entry([{"role": "system", "content": "stable!"}]))
        same_order_comparison = compare_entries(old, same_order)
        self.assertGreater(
            same_order_comparison.common_prefix_chars,
            comparison.common_prefix_chars,
        )

    def test_provider_cache_tokens_reads_nested_usage_fields(self):
        from scripts.compare_llm_chat_prompts import build_entry_view, cache_rate, provider_cache_tokens

        usage = {
            "prompt_tokens": 5000,
            "prompt_tokens_details": {
                "cached_tokens": 4096,
            },
        }

        self.assertEqual(provider_cache_tokens(usage), 4096)
        self.assertAlmostEqual(cache_rate(usage), 4096 / 5000)

        view = build_entry_view(0, {
            "session_id": "telegram:1",
            "time": "2026-06-28T20:00:00",
            "ts": 1,
            "request": {"body": {"messages": []}},
            "usage": {
                "prompt_tokens": 5000,
                "cached_tokens": 0,
                "raw": usage,
            },
        })
        self.assertEqual(provider_cache_tokens(view.usage), 4096)


class ModelProfileTestCase(ServiceFixtureMixin, unittest.TestCase):
    """模型 profile 固定思考、去 kimi 等配置测试。"""

    def test_default_profiles_contain_only_expected_models(self):
        from telegram_comfyui_selfie.defaults import DEFAULT_CONFIG

        profiles = DEFAULT_CONFIG["global_model_profiles"]
        ids = set(profiles.keys())
        self.assertEqual(
            ids,
            {
                "deepseek-v4.1-flash", "glm-5.2", "glm-5.3-flash", "kimi-k2.7-code",
                "mimo-v2.6-pro", "mimo-v2.6-flash", "deepseek-v4-pro", "deepseek-v4-flash",
            },
        )
        channels = DEFAULT_CONFIG["model_channels"]
        for pid, profile in profiles.items():
            # 端点与密钥只存在于渠道，profile 不再保存副本。
            self.assertIn(profile.get("channel"), channels, f"{pid} 应声明有效渠道")
            self.assertNotIn("api_key", profile, f"{pid} 不应自带密钥")
            self.assertNotIn("base_url", profile, f"{pid} 不应自带 Base URL")
        self.assertEqual(DEFAULT_CONFIG["default_chat_model_profile"], "deepseek-v4.1-flash")
        self.assertEqual(DEFAULT_CONFIG["default_fast_model_profile"], "deepseek-v4-flash")
        deepseek_prompt = profiles["deepseek-v4.1-flash"]["extra_prompt"]
        self.assertIn("我守着", deepseek_prompt)
        self.assertIn("你自己信吗", deepseek_prompt)
        self.assertNotIn("允许同样简单直接地回答", deepseek_prompt)

    def test_default_chat_max_tokens_is_high_enough_for_thinking(self):
        svc = self.make_service()
        resolved = svc._resolved_llm_config("chat", "telegram:1")
        self.assertEqual(str(resolved.get("max_tokens")), "12000")

    def test_user_thinking_settings_override_profile(self):
        async def run():
            svc = self.make_service()
            # 默认 chat=deepseek-v4.1-flash（profile disable_thinking=false → 思考开）、
            # fast=deepseek-v4-flash（思考关）
            _, _, chat_thinking = svc._resolve_llm_profile("chat", "telegram:1")
            _, _, fast_thinking = svc._resolve_llm_profile("image", "telegram:1")
            self.assertTrue(chat_thinking, "默认 chat profile 思考开启")
            self.assertFalse(fast_thinking, "默认 fast profile 思考关闭")

            # 用户显式设置覆盖 profile
            svc.app_store.update_user_model_settings(
                "1", chat_profile_id="deepseek-v4.1-flash", chat_thinking=False,
                fast_profile_id="deepseek-v4-flash", fast_thinking=True,
            )
            _, _, chat_thinking = svc._resolve_llm_profile("chat", "telegram:1")
            _, _, fast_thinking = svc._resolve_llm_profile("image", "telegram:1")
            self.assertFalse(chat_thinking, "用户关闭思考应覆盖默认 chat profile 的默认开启")
            self.assertTrue(fast_thinking, "用户开启思考应覆盖 fast profile 默认关闭")

            # 切到 glm-5.2（profile 默认关闭），用户开启应生效
            svc.app_store.update_user_model_settings("1", fast_profile_id="glm-5.2", fast_thinking=True)
            _, _, glm_thinking = svc._resolve_llm_profile("image", "telegram:1")
            self.assertTrue(glm_thinking, "glm-5.2 profile 默认关闭，但用户开启应生效")

        asyncio.run(run())

    def test_global_thinking_enabled_config_overrides_profile(self):
        async def run():
            svc = self.make_service()
            # 全局配置强制开启 fast thinking，覆盖 deepseek-flash 默认关闭
            svc.config["fast_thinking_enabled"] = True
            _, _, fast_thinking = svc._resolve_llm_profile("image", "telegram:1")
            self.assertTrue(fast_thinking)

            # 全局配置强制关闭 chat thinking，覆盖 deepseek-pro 默认开启
            svc.config["chat_thinking_enabled"] = "false"
            _, _, chat_thinking = svc._resolve_llm_profile("chat", "telegram:1")
            self.assertFalse(chat_thinking)

            # 用户设置优先于全局配置
            svc.app_store.update_user_model_settings("1", fast_thinking=False)
            _, _, fast_thinking = svc._resolve_llm_profile("image", "telegram:1")
            self.assertFalse(fast_thinking)

        asyncio.run(run())

    def test_custom_profile_uses_model_bound_thinking(self):
        async def run():
            svc = self.make_service()
            svc.app_store.upsert_model_profile("1", "custom", {
                "name": "Custom", "base_url": "http://localhost/v1", "api_key": "k",
                "model": "custom-model", "timeout": 120, "disable_thinking": True,
            })
            svc.app_store.update_user_model_settings("1", chat_profile_id="custom")
            _, _, thinking = svc._resolve_llm_profile("chat", "telegram:1")
            self.assertFalse(thinking, "profile disable_thinking=True 默认关闭思考")

            # 用户显式开启思考应覆盖 profile
            svc.app_store.update_user_model_settings("1", chat_thinking=True)
            _, _, thinking = svc._resolve_llm_profile("chat", "telegram:1")
            self.assertTrue(thinking, "用户显式开启思考应覆盖 profile disable_thinking")

        asyncio.run(run())

    def test_vision_profile_thinking_settings(self):
        async def run():
            svc = self.make_service()
            svc.app_store.upsert_model_profile("1", "vision", {
                "name": "Vision", "base_url": "http://localhost/v1", "api_key": "vk",
                "model": "vision-model", "disable_thinking": True,
            })
            svc.app_store.update_user_model_settings("1", vision_profile_id="vision")
            _, _, thinking = svc._resolve_llm_profile("vision", "telegram:1")
            self.assertFalse(thinking, "vision profile 默认关闭思考")

            # 用户显式开启 vision 思考
            svc.app_store.update_user_model_settings("1", vision_thinking=True)
            _, _, thinking = svc._resolve_llm_profile("vision", "telegram:1")
            self.assertTrue(thinking, "用户显式开启 vision 思考应生效")

            # 用户清除设置回到跟随 profile
            svc.app_store.update_user_model_settings("1", vision_thinking=None)
            _, _, thinking = svc._resolve_llm_profile("vision", "telegram:1")
            self.assertFalse(thinking, "清除用户设置后回到 profile 默认")

        asyncio.run(run())

    def test_model_settings_api_roundtrips_thinking_tri_state(self):
        from telegram_comfyui_selfie.webui_models import api_update_model_settings

        async def run():
            svc = self.make_service()
            # 三态设置：chat=false、fast=true、vision 未设置
            response = await api_update_model_settings(JsonRequest(svc, {
                "chat_thinking": False,
                "fast_thinking": True,
                "vision_thinking": "",
            }))
            data = json.loads(response.text)
            self.assertTrue(data["ok"])
            settings = data["settings"]
            self.assertFalse(settings["chat_thinking"])
            self.assertTrue(settings["fast_thinking"])
            self.assertIsNone(settings["vision_thinking"])

            # 清除为跟随 profile
            response = await api_update_model_settings(JsonRequest(svc, {
                "chat_thinking": "",
                "fast_thinking": "false",
                "vision_thinking": "true",
            }))
            data = json.loads(response.text)
            self.assertIsNone(data["settings"]["chat_thinking"])
            self.assertFalse(data["settings"]["fast_thinking"])
            self.assertTrue(data["settings"]["vision_thinking"])

        asyncio.run(run())

    def test_vision_profile_is_optional_and_user_scoped(self):
        async def run():
            svc = self.make_service()
            self.assertFalse(svc.has_llm_config("vision", "telegram:1"))
            svc.app_store.upsert_model_profile("1", "vision", {
                "name": "Vision", "base_url": "http://localhost/v1", "api_key": "vk",
                "model": "vision-model", "disable_thinking": True,
            })
            svc.app_store.update_user_model_settings("1", vision_profile_id="vision")

            self.assertTrue(svc.has_llm_config("vision", "telegram:1"))
            self.assertFalse(svc.has_llm_config("vision", "telegram:2"))
            profile_id, _, thinking = svc._resolve_llm_profile("vision", "telegram:1")
            self.assertEqual(profile_id, "vision")
            self.assertFalse(thinking)

        asyncio.run(run())

    def test_vision_profile_can_follow_global_or_be_explicitly_disabled(self):
        from telegram_comfyui_selfie.llm_runtime import VISION_PROFILE_DISABLED_ID
        from telegram_comfyui_selfie.webui_models import api_model_profiles, api_update_model_settings

        async def run():
            svc = self.make_service()
            svc.config["global_model_profiles"] = {
                "global-vision": {
                    "name": "Global Vision",
                    "base_url": "https://vision.example/v1",
                    "api_key": "vision-key",
                    "model": "vision-model",
                    "disable_thinking": True,
                },
            }
            svc.config["default_vision_model_profile"] = "global-vision"
            request = JsonRequest(
                svc,
                {},
                web_auth={"role": "user", "user_id": "1", "token": "test"},
            )

            followed = svc._resolved_llm_config("vision", "telegram:1")
            self.assertEqual(followed["profile_id"], "global-vision")
            self.assertTrue(svc.has_llm_config("vision", "telegram:1"))

            disabled_response = await api_update_model_settings(JsonRequest(
                svc,
                {"vision_profile_id": VISION_PROFILE_DISABLED_ID},
                web_auth=request["web_auth"],
            ))
            self.assertEqual(
                json.loads(disabled_response.text)["settings"]["vision_profile_id"],
                VISION_PROFILE_DISABLED_ID,
            )
            disabled = svc._resolved_llm_config("vision", "telegram:1")
            self.assertEqual(disabled["profile_id"], VISION_PROFILE_DISABLED_ID)
            self.assertFalse(svc.has_llm_config("vision", "telegram:1"))

            model_data = json.loads((await api_model_profiles(request)).text)
            self.assertEqual(model_data["vision_disabled_profile_id"], VISION_PROFILE_DISABLED_ID)
            self.assertTrue(model_data["resolved"]["vision"]["disabled"])

            await api_update_model_settings(JsonRequest(
                svc,
                {"vision_profile_id": ""},
                web_auth=request["web_auth"],
            ))
            followed_again = svc._resolved_llm_config("vision", "telegram:1")
            self.assertEqual(followed_again["profile_id"], "global-vision")

        asyncio.run(run())

    def test_model_settings_roundtrip_reasoning_effort_in_same_field(self):
        from telegram_comfyui_selfie.webui_models import api_update_model_settings

        async def run():
            svc = self.make_service()
            response = await api_update_model_settings(JsonRequest(svc, {
                "chat_thinking": "high",
                "fast_thinking": "minimal",
                "vision_thinking": "none",
            }))
            data = json.loads(response.text)

            self.assertTrue(data["ok"])
            self.assertEqual(data["settings"]["chat_thinking"], "high")
            self.assertEqual(data["settings"]["fast_thinking"], "minimal")
            self.assertEqual(data["settings"]["vision_thinking"], "none")
            stored = svc.app_store.get_user_model_settings("admin")
            self.assertEqual(stored["chat_thinking"], "high")

            response = await api_update_model_settings(JsonRequest(svc, {"chat_thinking": "turbo"}))
            self.assertEqual(response.status, 400)
            self.assertIn("effort", json.loads(response.text)["error"])

        asyncio.run(run())

    def test_global_profile_reasoning_effort_is_validated_saved_and_resolved(self):
        from telegram_comfyui_selfie.webui_models import api_save_model_profile

        async def run():
            svc = self.make_service()
            svc.config["default_chat_model_profile"] = "effort-model"
            response = await api_save_model_profile(JsonRequest(
                svc,
                {
                    "_scope": "global",
                    "name": "Effort Model",
                    "base_url": "https://models.example/v1",
                    "api_key": "secret",
                    "model": "reasoning-model",
                    "protocol": "gemini",
                    "thinking_effort": "high",
                    "extra_prompt": "只修正这个模型的口癖。",
                },
                match_info={"profile_id": "effort-model"},
            ))

            self.assertTrue(json.loads(response.text)["ok"])
            profile = svc.config["global_model_profiles"]["effort-model"]
            self.assertEqual(profile["thinking_effort"], "high")
            self.assertEqual(profile["extra_prompt"], "只修正这个模型的口癖。")
            svc.reload_config_from_disk()
            resolved = svc._resolved_llm_config("chat", "")
            self.assertTrue(resolved["thinking"])
            self.assertEqual(resolved["thinking_effort"], "high")
            self.assertEqual(resolved["protocol"], "gemini")

            svc.config["chat_thinking_enabled"] = "low"
            resolved = svc._resolved_llm_config("chat", "telegram:1")
            self.assertEqual(resolved["thinking_effort"], "low")
            svc.app_store.update_user_model_settings("1", chat_thinking="max")
            resolved = svc._resolved_llm_config("chat", "telegram:1")
            self.assertEqual(resolved["thinking_effort"], "max")

            invalid = await api_save_model_profile(JsonRequest(
                svc,
                {
                    "_scope": "global",
                    "name": "Invalid",
                    "base_url": "https://models.example/v1",
                    "model": "invalid-model",
                    "thinking_effort": "turbo",
                },
                match_info={"profile_id": "invalid-effort"},
            ))
            self.assertEqual(invalid.status, 400)
            self.assertIn("effort", json.loads(invalid.text)["error"])
            self.assertNotIn("invalid-effort", svc.config["global_model_profiles"])

            response = await api_save_model_profile(JsonRequest(
                svc, {"protocol": "anthropic", "thinking_effort": "medium", "model": "claude-sonnet-5-5"},
                match_info={"profile_id": "my-claude"}, web_auth={"role": "user", "user_id": "1"},
            ))
            self.assertEqual(response.status, 200)
            private = svc.app_store.list_model_profiles("1")["my-claude"]
            self.assertEqual((private["protocol"], private["thinking_effort"]), ("anthropic", "medium"))
            response = await api_save_model_profile(JsonRequest(
                svc, {"protocol": "unknown"}, match_info={"profile_id": "my-claude"},
                web_auth={"role": "user", "user_id": "1"},
            ))
            self.assertEqual(response.status, 400)

        asyncio.run(run())

    def test_kimi_k27_forces_thinking_and_rejects_none_profile_default(self):
        from telegram_comfyui_selfie.model_thinking import is_kimi_k27_model
        from telegram_comfyui_selfie.webui_models import api_save_model_profile

        async def run():
            svc = self.make_service()
            svc.config["global_model_profiles"] = {
                "kimi": {
                    "name": "Kimi K2.7 Code",
                    "base_url": "https://opencode.ai/zen/go/v1",
                    "api_key": "secret",
                    "model": "kimi-k2.7-code",
                    "disable_thinking": True,
                },
            }
            svc.config["default_chat_model_profile"] = "kimi"
            svc.app_store.update_user_model_settings("1", chat_thinking="none")

            resolved = svc._resolved_llm_config("chat", "telegram:1")
            self.assertTrue(resolved["thinking"])
            self.assertEqual(resolved["thinking_effort"], "")
            self.assertTrue(resolved["thinking_locked"])
            self.assertEqual(resolved["thinking_control"], "model_name")
            self.assertTrue(is_kimi_k27_model("kimi-for-coding-highspeed"))

            svc.app_store.update_user_model_settings("1", chat_thinking="high")
            resolved = svc._resolved_llm_config("chat", "telegram:1")
            self.assertEqual(resolved["thinking_effort"], "high")

            rejected = await api_save_model_profile(JsonRequest(
                svc,
                {
                    "_scope": "global",
                    "name": "Invalid Kimi",
                    "base_url": "https://opencode.ai/zen/go/v1",
                    "model": "kimi-k2.7-code",
                    "thinking_effort": "none",
                },
                match_info={"profile_id": "invalid-kimi"},
            ))
            self.assertEqual(rejected.status, 400)
            self.assertIn("不接受 effort=none", json.loads(rejected.text)["error"])

        asyncio.run(run())

    def test_custom_deepseek_v4_profile_infers_thinking_param_protocol(self):
        svc = self.make_service()
        svc.config["global_model_profiles"] = {
            "custom-deepseek": {
                "base_url": "https://api.deepseek.com",
                "api_key": "secret",
                "model": "deepseek-v4-flash",
            },
        }
        svc.config["default_fast_model_profile"] = "custom-deepseek"

        resolved = svc._resolved_llm_config("fast", "")

        self.assertEqual(resolved["thinking_control"], "param")

    def test_llm_message_metrics_count_explicit_and_tagged_thinking(self):
        from telegram_comfyui_selfie.llm_runtime import llm_message_text_metrics

        explicit = llm_message_text_metrics({
            "reasoning_content": "逐步分析",
            "content": "OK",
        })
        self.assertEqual(explicit["thinking_length"], len("逐步分析"))
        self.assertEqual(explicit["reply_length"], len("OK"))
        self.assertEqual(explicit["reply"], "OK")
        self.assertEqual(explicit["length_unit"], "characters")

        tagged = llm_message_text_metrics({
            "content": "<thinking>先观察</thinking><analysis>再确认</analysis>红色",
        })
        self.assertEqual(tagged["thinking_length"], len("先观察\n再确认"))
        self.assertEqual(tagged["reply_length"], len("红色"))
        self.assertEqual(tagged["reply"], "红色")

    def test_model_test_api_reports_thinking_and_reply_lengths(self):
        from telegram_comfyui_selfie.webui import api_test_llm

        async def run():
            svc = self.make_service()
            svc._resolved_llm_config = Mock(return_value={
                "profile_id": "reasoning",
                "model": "reasoning-model",
                "thinking": True,
                "thinking_effort": "medium",
            })
            svc._call_llm_messages = AsyncMock(return_value={
                "choices": [{
                    "finish_reason": "stop",
                    "message": {
                        "reasoning_content": "先分析再作答",
                        "content": "OK",
                    },
                }],
            })

            response = await api_test_llm(JsonRequest(svc, {"purpose": "chat"}))
            data = json.loads(response.text)

            self.assertTrue(data["ok"])
            self.assertEqual(data["thinking_length"], len("先分析再作答"))
            self.assertEqual(data["reply_length"], len("OK"))
            self.assertEqual(data["reply"], "OK")
            self.assertEqual(data["profile_id"], "reasoning")
            self.assertEqual(data["model"], "reasoning-model")
            self.assertEqual(data["thinking_effort"], "medium")
            self.assertEqual(data["finish_reason"], "stop")
            call = svc._call_llm_messages.await_args
            self.assertEqual(call.kwargs["purpose"], "chat")
            self.assertEqual(call.kwargs["tag"], "gui-test-chat")

        asyncio.run(run())

    def test_vision_model_test_uses_multimodal_request_and_reports_lengths(self):
        from telegram_comfyui_selfie.webui import api_test_llm

        async def run():
            svc = self.make_service()
            svc._resolved_llm_config = Mock(return_value={
                "profile_id": "vision",
                "model": "vision-model",
                "thinking": False,
                "thinking_effort": "none",
            })
            svc._call_llm_messages = AsyncMock(return_value={
                "choices": [{"finish_reason": "stop", "message": {"content": "红色"}}],
            })

            response = await api_test_llm(JsonRequest(svc, {"purpose": "vision"}))
            data = json.loads(response.text)

            self.assertEqual(data["thinking_length"], 0)
            self.assertEqual(data["reply_length"], len("红色"))
            call = svc._call_llm_messages.await_args
            self.assertEqual(call.kwargs["purpose"], "vision")
            content = call.args[0][1]["content"]
            self.assertEqual(content[1]["type"], "image_url")
            self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/png;base64,"))

        asyncio.run(run())

    def test_profile_extra_prompt_is_scoped_and_sent_before_current_input(self):
        async def run():
            svc = self.make_service()
            svc.config["global_model_profiles"] = {
                "chat-model": {
                    "base_url": "https://models.example/v1",
                    "api_key": "secret",
                    "model": "chat-model",
                    "extra_prompt": "避免深沉腔，直接回应。",
                },
                "fast-model": {
                    "base_url": "https://models.example/v1",
                    "api_key": "secret",
                    "model": "fast-model",
                    "extra_prompt": "严格保持结构化输出。",
                },
            }
            svc.config["default_chat_model_profile"] = "chat-model"
            svc.config["default_fast_model_profile"] = "fast-model"
            captured = []

            class FakeResponse:
                status = 200

                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

            class FakeSession:
                def __init__(self, *args, **kwargs):
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

                def post(self, url, **kwargs):
                    captured.append(copy.deepcopy(kwargs["json"]))
                    return FakeResponse()

            output = {"choices": [{"message": {"content": "ok"}}], "usage": {}}
            original = [
                {"role": "system", "content": "stable"},
                {"role": "system", "content": "dynamic"},
                {"role": "user", "content": "hello"},
                {"role": "assistant", "content": "old reply"},
                {"role": "user", "content": "current"},
            ]
            with patch("telegram_comfyui_selfie.llm_runtime.aiohttp.ClientSession", FakeSession), \
                 patch("telegram_comfyui_selfie.llm_runtime.read_limited_json", AsyncMock(return_value=output)):
                await svc._call_llm_messages(original, purpose="chat", session_id="telegram:1")
                await svc._call_llm_messages(
                    [{"role": "system", "content": "task"}, {"role": "user", "content": "input"}],
                    purpose="fast",
                    session_id="telegram:1",
                )

            chat_messages = captured[0]["messages"]
            self.assertEqual([item["content"] for item in chat_messages[:4]], [
                "stable", "dynamic", "避免深沉腔，直接回应。", "hello",
            ])
            self.assertEqual(chat_messages[-1]["content"], "current")
            self.assertNotIn("extra_prompt", original[0])
            self.assertEqual(
                [item["content"] for item in captured[1]["messages"]],
                ["task", "严格保持结构化输出。", "input"],
            )

        asyncio.run(run())

    def test_reasoning_effort_request_and_full_chat_endpoint_are_supported(self):
        async def run():
            svc = self.make_service()
            svc.config["global_model_profiles"] = {
                "effort": {
                    "name": "Effort",
                    "base_url": "https://opencode.example/zen/go/v1/chat/completions",
                    "api_key": "secret",
                    "model": "gpt-effort",
                    "disable_thinking": True,
                    "thinking_control": "param_always",
                },
            }
            svc.config["default_chat_model_profile"] = "effort"
            svc.app_store.update_user_model_settings("1", chat_thinking="high")
            effort_resolved = svc._resolved_llm_config("chat", "telegram:1")
            self.assertTrue(effort_resolved["thinking"])
            self.assertEqual(effort_resolved["thinking_effort"], "high")
            forced_off = svc._resolved_llm_config("chat", "telegram:1", disable_thinking=True)
            self.assertFalse(forced_off["thinking"])
            self.assertEqual(forced_off["thinking_effort"], "")
            captured: list[tuple[str, dict]] = []

            class FakeResponse:
                status = 200

                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

                async def json(self):
                    return {"choices": [{"message": {"content": "ok"}}], "usage": {}}

            class FakeSession:
                def __init__(self, *args, **kwargs):
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

                def post(self, url, **kwargs):
                    captured.append((url, copy.deepcopy(kwargs["json"])))
                    return FakeResponse()

            with patch("telegram_comfyui_selfie.llm_runtime.aiohttp.ClientSession", FakeSession):
                await svc._call_llm_messages(
                    [{"role": "user", "content": "hello"}],
                    purpose="chat",
                    session_id="telegram:1",
                )
                svc.app_store.update_user_model_settings("1", chat_thinking="none")
                await svc._call_llm_messages(
                    [{"role": "user", "content": "hello"}],
                    purpose="chat",
                    session_id="telegram:1",
                )
                svc.app_store.update_user_model_settings("1", chat_thinking=False)
                await svc._call_llm_messages(
                    [{"role": "user", "content": "hello"}],
                    purpose="chat",
                    session_id="telegram:1",
                )
                svc.config["global_model_profiles"]["effort"]["thinking_control"] = "model_name"
                svc.app_store.update_user_model_settings("1", chat_thinking="none")
                await svc._call_llm_messages(
                    [{"role": "user", "content": "hello"}],
                    purpose="chat",
                    session_id="telegram:1",
                )
                svc.config["global_model_profiles"]["effort"]["thinking_control"] = "effort_off"
                await svc._call_llm_messages(
                    [{"role": "user", "content": "hello"}], purpose="chat", session_id="telegram:1",
                )
                svc.app_store.update_user_model_settings("1", chat_thinking="medium")
                await svc._call_llm_messages(
                    [{"role": "user", "content": "hello"}], purpose="chat", session_id="telegram:1",
                )
                await svc._call_llm_messages(
                    [{"role": "user", "content": "hello"}], purpose="chat", session_id="telegram:1", disable_thinking=True,
                )

            self.assertEqual(captured[0][0], "https://opencode.example/zen/go/v1/chat/completions")
            self.assertEqual(captured[0][1]["reasoning_effort"], "high")
            self.assertEqual(captured[0][1]["thinking"], {"type": "enabled"})
            self.assertNotIn("reasoning_effort", captured[1][1])
            self.assertEqual(captured[1][1]["thinking"], {"type": "disabled"})
            self.assertNotIn("reasoning_effort", captured[2][1])
            self.assertEqual(captured[2][1]["thinking"], {"type": "disabled"})
            self.assertEqual(captured[3][1]["reasoning_effort"], "none")
            self.assertNotIn("thinking", captured[3][1])
            self.assertEqual([body["reasoning_effort"] for _, body in captured[4:]], ["off", "medium", "off"])
            self.assertTrue(all("thinking" not in body for _, body in captured[4:]))
            resolved = svc._resolved_llm_config("chat", "telegram:1")
            self.assertEqual(resolved["api_base"], "https://opencode.example/zen/go/v1")

        asyncio.run(run())

    def test_native_protocols_send_images_and_continue_signed_tool_turns(self):
        gemini_turn = [
            {"thought": True, "text": "thinking"},
            {"functionCall": {"name": "get_color", "args": {"id": "A"}}, "thoughtSignature": "gemini-signature"},
        ]
        claude_turn = [
            {"type": "thinking", "thinking": "thinking", "signature": "claude-signature"},
            {"type": "tool_use", "id": "toolu_A", "name": "get_color", "input": {"id": "A"}},
        ]
        gemini_usage = {"promptTokenCount": 18, "candidatesTokenCount": 2, "thoughtsTokenCount": 3, "cachedContentTokenCount": 5}
        claude_usage = {"input_tokens": 11, "output_tokens": 5, "cache_read_input_tokens": 5, "cache_creation_input_tokens": 2}
        tools = [{"type": "function", "function": {"name": "get_color", "parameters": {"type": "object"}}}]

        class FakeSession:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            def post(self, url, **kwargs):
                captured.append((url, kwargs["headers"], kwargs["json"]))
                response = AsyncMock()
                response.__aenter__.return_value = response
                response.status = 200
                response.headers = {}
                response.content = None
                response.json.return_value = next(replies)
                return response

        for protocol, base_url, model, raw, final in (
            ("gemini", "https://api.teamorouter.com/v1", "gemini-4-hydrogen",
             {"candidates": [{"content": {"parts": gemini_turn}, "finishReason": "STOP"}], "usageMetadata": gemini_usage},
             {"candidates": [{"content": {"parts": [{"text": "BLUE"}]}, "finishReason": "STOP"}]}),
            ("anthropic", "https://api.commandcode.ai/provider", "claude-sonnet-5-5",
             {"content": claude_turn, "stop_reason": "tool_use", "usage": claude_usage},
             {"content": [{"type": "text", "text": "BLUE"}], "stop_reason": "end_turn"}),
        ):
            with self.subTest(protocol=protocol):
                svc = self.make_service()
                svc.config["global_model_profiles"] = {"native": {
                    "model": model, "base_url": base_url, "api_key": "TEST_KEY",
                    "protocol": protocol, "thinking_effort": "medium",
                }}
                svc.config["default_chat_model_profile"] = "native"
                captured = []
                replies = iter([raw, final, final])

                async def run():
                    messages = [
                        {"role": "system", "content": "Opening instruction"},
                        {"role": "user", "content": "Earlier question"},
                        {"role": "assistant", "content": "Earlier answer"},
                        {"role": "system", "content": "Current context"},
                        {"role": "user", "content": [
                            {"type": "text", "text": "Get the color"},
                            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                        ]},
                    ]
                    first = await svc._call_llm_messages(messages, tools=tools, tool_choice="auto", purpose="chat")
                    assistant = first["choices"][0]["message"]
                    self.assertEqual(assistant["reasoning_content"], "thinking")
                    self.assertFalse(assistant["content"])
                    self.assertEqual(first["usage"]["prompt_tokens"], 18)
                    self.assertEqual(first["usage"]["completion_tokens"], 5)
                    self.assertEqual(first["usage"]["prompt_tokens_details"]["cached_tokens"], 5)
                    self.assertEqual(first["choices"][0]["finish_reason"], "tool_calls")
                    follow_up = await svc._call_llm_messages([*messages, assistant, {
                        "role": "tool", "tool_call_id": assistant["tool_calls"][0]["id"], "content": "BLUE",
                    }], purpose="chat")
                    self.assertEqual(follow_up["choices"][0]["message"]["content"], "BLUE")
                    await svc._call_llm_messages(messages, purpose="chat", disable_thinking=True)

                with patch("telegram_comfyui_selfie.llm_runtime.aiohttp.ClientSession", side_effect=lambda **kw: FakeSession()):
                    asyncio.run(run())
                url, headers, body = captured[0]
                continuation, off = captured[1][2], captured[2][2]
                self.assertEqual(headers["Authorization"], "Bearer TEST_KEY")
                if protocol == "gemini":
                    self.assertNotIn("CommandCode-Session-Id", headers)
                    self.assertEqual(url, "https://api.teamorouter.com/v1beta/models/gemini-4-hydrogen:generateContent")
                    self.assertEqual(body["systemInstruction"]["parts"], [{"text": "Opening instruction"}])
                    self.assertEqual(body["generationConfig"]["thinkingConfig"]["thinkingLevel"], "MEDIUM")
                    self.assertEqual(body["contents"][-1]["parts"][-1]["inlineData"], {"mimeType": "image/png", "data": "AAAA"})
                    self.assertEqual(continuation["contents"][-2]["parts"], gemini_turn)
                    self.assertEqual(continuation["contents"][-1]["parts"][0]["functionResponse"], {"name": "get_color", "response": {"output": "BLUE"}})
                    self.assertEqual(off["generationConfig"]["thinkingConfig"]["thinkingLevel"], "LOW")
                else:
                    self.assertEqual(url, "https://api.commandcode.ai/provider/v1/messages")
                    self.assertTrue(headers["CommandCode-Session-Id"])
                    self.assertEqual({h["CommandCode-Session-Id"] for _, h, _ in captured},
                                     {headers["CommandCode-Session-Id"]})
                    self.assertNotIn("x-opencode-session", headers)
                    self.assertEqual(headers["anthropic-version"], "2023-06-01")
                    self.assertEqual(body["output_config"], {"effort": "medium"})
                    self.assertNotIn("temperature", body)
                    self.assertEqual(body["messages"][-1]["content"][-1]["source"]["data"], "AAAA")
                    self.assertEqual(continuation["messages"][-2]["content"], claude_turn)
                    self.assertEqual(continuation["messages"][-1]["content"][0]["tool_use_id"], "toolu_A")
                    self.assertEqual(off["thinking"], {"type": "adaptive"})
                    self.assertEqual(off["output_config"], {"effort": "low"})

    def test_provider_session_headers_and_custom_user_agent(self):
        """仅给匹配的网关发送对应会话头，跨请求稳定，不同对话彼此隔离。"""
        async def run():
            from telegram_comfyui_selfie.llm_metrics import request_observation
            from telegram_comfyui_selfie.llm_runtime import _provider_session_headers

            for url in ("", "https://api.example.com/v1", "https://opencode.ai.example/v1",
                        "https://commandcode.ai@example.com/v1", "https://notcommandcode.ai"):
                self.assertEqual(_provider_session_headers(url, "telegram:1"), {})

            svc = self.make_service()
            svc.config["global_model_profiles"] = {
                "go": {
                    "name": "OpenCode Go",
                    "base_url": "https://opencode.ai/zen/go/v1",
                    "api_key": "secret",
                    "model": "kimi-k3",
                },
            }
            svc.config["default_chat_model_profile"] = "go"
            captured: list[dict] = []

            class FakeResponse:
                status = 200

                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

                async def json(self):
                    return {"choices": [{"message": {"content": "ok"}}], "usage": {}}

            class FakeSession:
                def __init__(self, *args, **kwargs):
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

                def post(self, url, **kwargs):
                    captured.append(copy.deepcopy(kwargs["headers"]))
                    return FakeResponse()

            with patch("telegram_comfyui_selfie.llm_runtime.aiohttp.ClientSession", FakeSession):
                await svc._call_llm_messages(
                    [{"role": "user", "content": "hello"}],
                    purpose="chat",
                    session_id="telegram:42",
                )
                await svc._call_llm_messages(
                    [{"role": "user", "content": "hello again"}],
                    purpose="chat",
                    session_id="telegram:42",
                )
                await svc._call_llm_messages(
                    [{"role": "user", "content": "background"}],
                    purpose="fast",
                    session_id="",
                )
                base = "https://api.commandcode.ai/provider/v1"
                svc.config["global_model_profiles"]["go"]["base_url"] = base
                for sid in ("telegram:42", "telegram:42", "telegram:43", "长" * 500):
                    await svc._call_llm_messages(
                        [{"role": "user", "content": "hello"}], purpose="chat", session_id=sid,
                    )

            self.assertEqual(captured[0]["x-opencode-session"], "sucyubot-telegram-42")
            # 同一会话内会话 ID 必须稳定，供服务端优化路由与提示缓存。
            self.assertEqual(captured[0]["x-opencode-session"], captured[1]["x-opencode-session"])
            self.assertEqual(captured[0]["User-Agent"], "SucyuBot/1.0")
            self.assertEqual(captured[2]["x-opencode-session"], "sucyubot-task")
            self.assertNotIn("CommandCode-Session-Id", captured[0])
            ids = [h["CommandCode-Session-Id"] for h in captured[3:]]
            self.assertEqual(ids[0], ids[1])
            self.assertEqual(len(set(ids)), 3)
            for h in captured[3:]:
                self.assertNotIn("x-opencode-session", h)
                self.assertRegex(h["CommandCode-Session-Id"], r"^[!-~]{1,256}$")
                observed = request_observation({}, base, h)
                self.assertTrue(observed["route_hash"])
                self.assertNotIn(h["CommandCode-Session-Id"], str(observed))

        asyncio.run(run())

    def test_global_model_catalog_loads_once_and_deduplicates_sources(self):
        async def run():
            svc = self.make_service()
            svc.config["global_model_profiles"] = {
                "source-a": {
                    "base_url": "https://catalog.example/v1/chat/completions",
                    "api_key": "shared-key",
                    "model": "old-a",
                },
                "source-b": {
                    "base_url": "https://catalog.example/v1",
                    "api_key": "shared-key",
                    "model": "old-b",
                },
                "broken": {
                    "base_url": "https://broken.example/v1/chat/completions",
                    "api_key": "broken-key",
                    "model": "old-c",
                },
            }
            svc._global_model_catalog_loaded = False
            calls: list[tuple[str, dict]] = []

            class FakeResponse:
                def __init__(self, status, payload=None, text=""):
                    self.status = status
                    self._payload = payload
                    self._text = text

                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

                async def json(self):
                    return copy.deepcopy(self._payload)

                async def text(self):
                    return self._text

            class FakeSession:
                def __init__(self, *args, **kwargs):
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

                def get(self, url, **kwargs):
                    calls.append((url, dict(kwargs.get("headers") or {})))
                    if "broken.example" in url:
                        return FakeResponse(503, text="unavailable")
                    return FakeResponse(200, {
                        "data": [
                            {"id": "gpt-5"},
                            {"id": "gpt-5-mini"},
                            {"id": "gpt-5"},
                        ],
                    })

            with patch("telegram_comfyui_selfie.llm_runtime.aiohttp.ClientSession", FakeSession):
                first = await svc.load_global_model_catalog_once()
                second = await svc.load_global_model_catalog_once()

            self.assertEqual(len(calls), 2, "同 URL 与密钥的 profile 应合并为一次请求")
            self.assertIn(("https://catalog.example/v1/models", "Bearer shared-key"), {
                (url, headers.get("Authorization")) for url, headers in calls
            })
            self.assertEqual([item["id"] for item in first], ["gpt-5", "gpt-5-mini"])
            self.assertEqual(first[0]["source_profile_ids"], ["source-a", "source-b"])
            self.assertEqual(second, first)

        asyncio.run(run())

    def test_model_catalog_is_admin_only_and_can_reuse_source_secret(self):
        from telegram_comfyui_selfie.webui_models import api_model_profiles, api_save_model_profile

        async def run():
            svc = self.make_service()
            svc.config["global_model_profiles"] = {
                "source": {
                    "name": "Source",
                    "base_url": "https://catalog.example/v1/chat/completions",
                    "api_key": "source-secret",
                    "model": "old-model",
                },
            }
            svc._global_model_catalog = [{
                "id": "new-model",
                "api_base": "https://catalog.example/v1",
                "source_profile_id": "source",
                "source_profile_ids": ["source"],
            }]

            admin_response = await api_model_profiles(JsonRequest(svc, {}))
            admin_data = json.loads(admin_response.text)
            self.assertEqual(admin_data["available_global_models"][0]["id"], "new-model")

            user_request = JsonRequest(
                svc,
                {},
                web_auth={"role": "user", "user_id": "1", "token": "test"},
            )
            user_data = json.loads((await api_model_profiles(user_request)).text)
            self.assertEqual(user_data["available_global_models"], [])

            save_response = await api_save_model_profile(JsonRequest(
                svc,
                {
                    "_scope": "global",
                    "_catalog_source_profile_id": "source",
                    "name": "New",
                    "base_url": "https://catalog.example/v1",
                    "model": "new-model",
                },
                match_info={"profile_id": "new"},
            ))
            self.assertTrue(json.loads(save_response.text)["ok"])
            self.assertEqual(svc.config["global_model_profiles"]["new"]["api_key"], "source-secret")
            self.assertEqual(
                json.loads(save_response.text)["global_profiles"]["new"]["api_key"],
                "********",
            )

        asyncio.run(run())

    def test_global_model_profile_update_preserves_hidden_fields_and_delete_works(self):
        from telegram_comfyui_selfie.webui_models import api_delete_model_profile, api_save_model_profile

        async def run():
            svc = self.make_service()
            svc.config["global_model_profiles"] = {
                "editable": {
                    "name": "Before",
                    "base_url": "https://models.example/v1",
                    "api_key": "keep-secret",
                    "model": "old-model",
                    "disable_thinking": True,
                    "thinking_fixed": True,
                    "thinking_control": "param_always",
                },
            }

            save_response = await api_save_model_profile(JsonRequest(
                svc,
                {
                    "_scope": "global",
                    "name": "After",
                    "base_url": "https://models.example/v1/chat/completions",
                    "model": "new-model",
                    "max_tokens": "8192",
                    "timeout": "120",
                },
                match_info={"profile_id": "editable"},
            ))

            self.assertTrue(json.loads(save_response.text)["ok"])
            updated = svc.config["global_model_profiles"]["editable"]
            self.assertEqual(updated["name"], "After")
            self.assertEqual(updated["model"], "new-model")
            self.assertEqual(updated["api_key"], "keep-secret")
            self.assertTrue(updated["disable_thinking"])
            self.assertTrue(updated["thinking_fixed"])
            self.assertEqual(updated["thinking_control"], "param_always")

            delete_response = await api_delete_model_profile(JsonRequest(
                svc,
                {},
                match_info={"profile_id": "editable"},
                query={"scope": "global"},
            ))
            self.assertTrue(json.loads(delete_response.text)["ok"])
            self.assertNotIn("editable", svc.config["global_model_profiles"])

        asyncio.run(run())

    def test_global_model_profile_normalizes_provider_routing(self):
        """WebUI 保存全局 profile 时规范化路由字段：去空白去重，空值即删除。"""
        from telegram_comfyui_selfie.webui_models import api_save_model_profile

        async def run():
            svc = self.make_service()
            svc.config["model_channels"] = {
                "openrouter": {
                    "name": "OpenRouter",
                    "provider": "openrouter",
                    "base_url": "https://openrouter.ai/api/v1",
                    "api_key": "OR_CHANNEL_KEY",
                },
            }
            svc.config["global_model_profiles"] = {}

            response = await api_save_model_profile(JsonRequest(
                svc,
                {
                    "_scope": "global",
                    "name": "MiMo",
                    "channel": "openrouter",
                    "model": "xiaomi/mimo-v2.6-pro",
                    "provider_order": " deepinfra/fp8 , gmicloud ",
                    "provider_only": "",
                },
                match_info={"profile_id": "mimo-v2.6-pro"},
            ))
            self.assertTrue(json.loads(response.text)["ok"])
            saved = svc.config["global_model_profiles"]["mimo-v2.6-pro"]
            self.assertEqual(saved["provider_order"], "deepinfra/fp8,gmicloud")
            self.assertNotIn("provider_only", saved)
            self.assertNotIn("provider_allow_fallbacks", saved)

            cleared = await api_save_model_profile(JsonRequest(
                svc,
                {
                    "_scope": "global",
                    "name": "MiMo",
                    "channel": "openrouter",
                    "model": "xiaomi/mimo-v2.6-pro",
                    "provider_order": "",
                },
                match_info={"profile_id": "mimo-v2.6-pro"},
            ))
            self.assertTrue(json.loads(cleared.text)["ok"])
            self.assertNotIn("provider_order", svc.config["global_model_profiles"]["mimo-v2.6-pro"])

        asyncio.run(run())

    def test_channel_supplies_endpoint_and_provider_only_reaches_request_body(self):
        """渠道提供端点与密钥；profile 的 provider_only 落到请求体的 provider.only。"""
        from telegram_comfyui_selfie import llm_runtime

        async def run():
            svc = self.make_service()
            svc.config["model_channels"] = {
                "openrouter": {
                    "name": "OpenRouter",
                    "provider": "openrouter",
                    "base_url": "https://openrouter.ai/api/v1",
                    "api_key": "OR_CHANNEL_KEY",
                },
            }
            svc.config["global_model_profiles"] = {
                "mimo-v2.6-pro": {
                    "name": "MiMo v2.6 Pro · OR",
                    "channel": "openrouter",
                    "model": "xiaomi/mimo-v2.6-pro",
                    "provider_only": "deepinfra/fp8",
                },
            }
            svc.config["default_chat_model_profile"] = "mimo-v2.6-pro"
            resolved = svc._resolved_llm_config("chat", "telegram:1")
            self.assertEqual(resolved["api_base"], "https://openrouter.ai/api/v1")
            self.assertEqual(resolved["api_key"], "OR_CHANNEL_KEY")

            captured = {}

            class Response:
                status = 200

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    return False

            class Session:
                def __init__(self, *args, **kwargs):
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    return False

                def post(self, url, **kwargs):
                    captured["url"] = url
                    captured["json"] = kwargs.get("json")
                    return Response()

            output = {"choices": [{"message": {"content": "ok"}}], "usage": {}}
            with patch("telegram_comfyui_selfie.llm_runtime.aiohttp.ClientSession", Session), \
                 patch("telegram_comfyui_selfie.llm_runtime.read_limited_json", AsyncMock(return_value=output)), \
                 patch("telegram_comfyui_selfie.llm_runtime.read_limited_text", AsyncMock(return_value="")):
                await svc._call_llm_messages(
                    [{"role": "user", "content": "hi"}],
                    purpose="chat",
                    tag="channel-test",
                    session_id="telegram:1",
                )

            self.assertEqual(captured["url"], "https://openrouter.ai/api/v1/chat/completions")
            self.assertEqual(captured["json"]["model"], "xiaomi/mimo-v2.6-pro")
            self.assertEqual(captured["json"]["provider"], {"only": ["deepinfra/fp8"]})
            self.assertEqual(llm_runtime._normalize_provider_only(""), [])
            self.assertEqual(llm_runtime._normalize_provider_only("a/b, c/d"), ["a/b", "c/d"])

        asyncio.run(run())

    def test_provider_order_reaches_request_body_with_fallbacks_always_allowed(self):
        """provider_order 落成 provider.order 并固定允许回退；未声明时不带 provider 字段。"""
        from telegram_comfyui_selfie import llm_runtime

        async def run():
            svc = self.make_service()
            svc.config["model_channels"] = {
                "openrouter": {
                    "name": "OpenRouter",
                    "provider": "openrouter",
                    "base_url": "https://openrouter.ai/api/v1",
                    "api_key": "OR_CHANNEL_KEY",
                },
            }
            svc.config["global_model_profiles"] = {
                "mimo-v2.6-pro": {
                    "name": "MiMo v2.6 Pro · OR",
                    "channel": "openrouter",
                    "model": "xiaomi/mimo-v2.6-pro",
                    "provider_order": "deepinfra/fp8, gmicloud",
                },
                "mimo-v2.6-flash": {
                    "name": "MiMo v2.6 Flash · OR",
                    "channel": "openrouter",
                    "model": "xiaomi/mimo-v2.6-flash",
                },
            }

            captured = {}

            class Response:
                status = 200

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    return False

            class Session:
                def __init__(self, *args, **kwargs):
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    return False

                def post(self, url, **kwargs):
                    captured["json"] = kwargs.get("json")
                    return Response()

            output = {"choices": [{"message": {"content": "ok"}}], "usage": {}}
            for profile_id in ("mimo-v2.6-pro", "mimo-v2.6-flash"):
                svc.config["default_chat_model_profile"] = profile_id
                captured.clear()
                with patch("telegram_comfyui_selfie.llm_runtime.aiohttp.ClientSession", Session), \
                     patch("telegram_comfyui_selfie.llm_runtime.read_limited_json", AsyncMock(return_value=output)), \
                     patch("telegram_comfyui_selfie.llm_runtime.read_limited_text", AsyncMock(return_value="")):
                    await svc._call_llm_messages(
                        [{"role": "user", "content": "hi"}],
                        purpose="chat",
                        tag="provider-order-test",
                        session_id="telegram:1",
                    )
                if profile_id == "mimo-v2.6-pro":
                    self.assertEqual(
                        captured["json"]["provider"],
                        {"order": ["deepinfra/fp8", "gmicloud"], "allow_fallbacks": True},
                    )
                else:
                    self.assertNotIn("provider", captured["json"])

            self.assertEqual(llm_runtime._normalize_provider_order("  "), [])
            self.assertEqual(llm_runtime._normalize_provider_order(["a/b", "a/b", " c/d "]), ["a/b", "c/d"])

        asyncio.run(run())

    def test_user_channel_key_overrides_global_channel_per_user(self):
        """用户在用户页给自己填的渠道密钥只影响该用户，其他用户仍用全局渠道密钥。"""
        async def run():
            svc = self.make_service()
            svc.config["model_channels"] = {
                "commandcode": {
                    "name": "CommandCode",
                    "provider": "commandcode",
                    "base_url": "https://api.commandcode.ai/provider/v1",
                    "api_key": "ADMIN_KEY",
                },
            }
            svc.config["global_model_profiles"] = {
                "glm-5.2": {"channel": "commandcode", "model": "zai-org/GLM-5.2"},
            }
            svc.config["default_chat_model_profile"] = "glm-5.2"

            mine = svc._resolved_llm_config("chat", "telegram:1")
            self.assertEqual(mine["api_key"], "ADMIN_KEY")

            svc.app_store.upsert_model_channel("1", "commandcode", {
                "name": "CommandCode",
                "base_url": "https://api.commandcode.ai/provider/v1",
                "api_key": "MY_KEY",
            })
            mine = svc._resolved_llm_config("chat", "telegram:1")
            self.assertEqual(mine["api_key"], "MY_KEY")
            other = svc._resolved_llm_config("chat", "telegram:2")
            self.assertEqual(other["api_key"], "ADMIN_KEY")

            # 只填密钥时沿用全局渠道的 Base URL
            svc.app_store.upsert_model_channel("2", "commandcode", {"api_key": "OTHER_KEY"})
            other = svc._resolved_llm_config("chat", "telegram:2")
            self.assertEqual(other["api_key"], "OTHER_KEY")
            self.assertEqual(other["api_base"], "https://api.commandcode.ai/provider/v1")

        asyncio.run(run())

    def test_channel_api_saves_masks_and_refuses_delete_while_referenced(self):
        from telegram_comfyui_selfie.webui_models import api_delete_model_channel, api_save_model_channel

        async def run():
            svc = self.make_service()
            svc.config["model_channels"] = {}
            svc.config["global_model_profiles"] = {
                "glm-5.2": {"channel": "commandcode", "model": "zai-org/GLM-5.2"},
            }

            save_response = await api_save_model_channel(JsonRequest(
                svc,
                {
                    "_scope": "global",
                    "provider": "commandcode",
                    "name": "CommandCode",
                    "base_url": "https://api.commandcode.ai/provider/v1",
                    "api_key": "ADMIN_SECRET",
                },
                match_info={"channel_id": "commandcode"},
            ))
            payload = json.loads(save_response.text)
            self.assertEqual(svc.config["model_channels"]["commandcode"]["api_key"], "ADMIN_SECRET")
            self.assertEqual(payload["channels"]["commandcode"]["api_key"], "********")

            # 仍被 profile 引用的渠道不能删除，避免模型静默失去端点与密钥。
            refused = await api_delete_model_channel(JsonRequest(
                svc,
                {},
                match_info={"channel_id": "commandcode"},
                query={"scope": "global"},
            ))
            self.assertEqual(refused.status, 400)
            self.assertIn("commandcode", svc.config["model_channels"])

            # 未被引用的渠道可删除
            unused = await api_save_model_channel(JsonRequest(
                svc,
                {"_scope": "global", "provider": "openrouter", "base_url": "https://openrouter.ai/api/v1"},
                match_info={"channel_id": "openrouter"},
            ))
            self.assertTrue(json.loads(unused.text)["ok"])
            deleted = await api_delete_model_channel(JsonRequest(
                svc,
                {},
                match_info={"channel_id": "openrouter"},
                query={"scope": "global"},
            ))
            self.assertTrue(json.loads(deleted.text)["ok"])
            self.assertNotIn("openrouter", svc.config["model_channels"])

        asyncio.run(run())

    def test_user_channel_save_does_not_copy_admin_secret(self):
        """用户只填自己的密钥时，不可把管理员密钥抄进用户渠道行。"""
        from telegram_comfyui_selfie.webui_models import api_save_model_channel

        async def run():
            svc = self.make_service()
            svc.config["model_channels"] = {
                "openrouter": {
                    "name": "OpenRouter",
                    "provider": "openrouter",
                    "base_url": "https://openrouter.ai/api/v1",
                    "api_key": "ADMIN_SECRET",
                },
            }
            response = await api_save_model_channel(JsonRequest(
                svc,
                {"_scope": "user", "api_key": "MY_KEY"},
                match_info={"channel_id": "openrouter"},
                web_auth={"role": "user", "user_id": "1", "token": "test"},
            ))
            self.assertTrue(json.loads(response.text)["ok"])
            stored = svc.app_store.list_model_channels("1")["openrouter"]
            self.assertEqual(stored["api_key"], "MY_KEY")
            self.assertEqual(stored["base_url"], "https://openrouter.ai/api/v1")
            self.assertEqual(svc.config["model_channels"]["openrouter"]["api_key"], "ADMIN_SECRET")

        asyncio.run(run())

    def test_service_loads_model_catalog_before_web_console(self):
        async def run():
            svc = self.make_service()
            svc.config["web_enabled"] = True
            svc.config["telegram_bot_token"] = ""
            svc.load_global_model_catalog_once = AsyncMock(return_value=[])

            async def start_web():
                svc.load_global_model_catalog_once.assert_awaited_once()
                svc._stop_event.set()

            svc.start_web_console = AsyncMock(side_effect=start_web)
            svc.stop_bot = AsyncMock()
            svc.stop_web_console = AsyncMock()
            svc.close = AsyncMock()

            await svc.run()

            svc.start_web_console.assert_awaited_once()

        asyncio.run(run())

    def test_native_multimodal_matches_resolved_endpoint_and_model(self):
        svc = self.make_service()
        for profile_id in ("chat-copy", "vision-copy"):
            svc.app_store.upsert_model_profile("1", profile_id, {
                "name": profile_id,
                "base_url": (
                    "https://multimodal.example/v1/chat/completions"
                    if profile_id == "vision-copy"
                    else "https://multimodal.example/v1/"
                ),
                "api_key": f"key-{profile_id}",
                "model": "same-multimodal-model",
                "disable_thinking": True,
            })
        svc.app_store.update_user_model_settings(
            "1",
            chat_profile_id="chat-copy",
            vision_profile_id="vision-copy",
        )

        self.assertTrue(svc._chat_uses_native_multimodal("telegram:1"))

        svc.app_store.upsert_model_profile("1", "vision-copy", {
            "name": "vision-copy",
            "base_url": "https://multimodal.example/v1/",
            "api_key": "key-vision-copy",
            "model": "different-model",
            "disable_thinking": True,
        })
        self.assertFalse(svc._chat_uses_native_multimodal("telegram:1"))

    def test_resolved_config_honors_fixed_thinking_for_glm(self):
        async def run():
            svc = self.make_service()
            svc.app_store.update_user_model_settings("1", chat_profile_id="glm-5.2")
            resolved = svc._resolved_llm_config("chat", "telegram:1")
            self.assertFalse(resolved["thinking"])
            self.assertEqual(resolved["thinking_control"], "param")

        asyncio.run(run())


class ConfigTransactionTestCase(ServiceFixtureMixin, unittest.TestCase):
    """Web 配置候选校验与原子落盘事务测试。"""

    def test_enabling_animaflow_forces_discovery_and_applies_workflow_defaults(self):
        from telegram_comfyui_selfie.webui_models import api_save_config

        async def run():
            svc = self.make_service()
            discovered = {
                "selected": "anima29_turbo",
                "defaults": {"cfg": 1.0, "steps": 8},
                "workflows": [{"name": "anima29_turbo", "description": "turbo"}],
                "schema": {},
                "knowledge": {},
            }
            discover_mock = AsyncMock(return_value=discovered)

            with patch(
                "telegram_comfyui_selfie.webui_models.inspect_animaflow_workflow",
                new=discover_mock,
            ):
                response = await api_save_config(JsonRequest(svc, {
                    "values": {
                        "animaflow_enabled": True,
                        "animaflow_workflow": "anima29_turbo",
                        # 开启时必须以工作流默认值为准，不能保留表单里的旧值。
                        "animaflow_cfg": "7",
                        "animaflow_steps": "99",
                    }
                }))

            self.assertEqual(response.status, 200)
            discover_mock.assert_awaited_once_with(svc, "anima29_turbo", force=True)
            self.assertTrue(svc.config["animaflow_enabled"])
            self.assertEqual(svc.config["animaflow_workflow"], "anima29_turbo")
            self.assertEqual(svc.config["animaflow_cfg"], "1.0")
            self.assertEqual(svc.config["animaflow_steps"], "8")
            persisted = json.loads(svc.config_path.read_text(encoding="utf-8"))
            self.assertEqual(persisted["animaflow_cfg"], "1.0")
            self.assertEqual(persisted["animaflow_steps"], "8")

        asyncio.run(run())

    def test_animaflow_discovery_failure_does_not_mutate_runtime_or_file(self):
        from telegram_comfyui_selfie.animaflow_runtime import AnimaFlowError
        from telegram_comfyui_selfie.webui_models import api_save_config

        async def run():
            svc = self.make_service()
            before_config = copy.deepcopy(svc.config)
            before_file = svc.config_path.read_bytes()
            discover_mock = AsyncMock(side_effect=AnimaFlowError("工作流目录不可用"))

            with patch(
                "telegram_comfyui_selfie.webui_models.inspect_animaflow_workflow",
                new=discover_mock,
            ):
                response = await api_save_config(JsonRequest(svc, {
                    "values": {"animaflow_enabled": True},
                }))

            self.assertEqual(response.status, 502)
            self.assertIn("工作流目录不可用", json.loads(response.text)["error"])
            discover_mock.assert_awaited_once()
            self.assertEqual(svc.config, before_config)
            self.assertEqual(svc.config_path.read_bytes(), before_file)

        asyncio.run(run())

    def test_switching_animaflow_workflow_resets_cfg_and_steps(self):
        from telegram_comfyui_selfie.webui_models import api_save_config

        async def run():
            svc = self.make_service()
            svc.config.update({
                "animaflow_enabled": True,
                "animaflow_workflow": "legacy_turbo",
                "animaflow_cfg": "2.5",
                "animaflow_steps": "20",
            })
            svc.save_config()
            discover_mock = AsyncMock(return_value={
                "selected": "anima29_turbo",
                "defaults": {"cfg": 1.0, "steps": 8},
                "workflows": [],
                "schema": {},
                "knowledge": {},
            })

            with patch(
                "telegram_comfyui_selfie.webui_models.inspect_animaflow_workflow",
                new=discover_mock,
            ):
                response = await api_save_config(JsonRequest(svc, {
                    "values": {
                        "animaflow_workflow": "anima29_turbo",
                        "animaflow_cfg": "6",
                        "animaflow_steps": "60",
                    }
                }))

            self.assertEqual(response.status, 200)
            discover_mock.assert_awaited_once_with(svc, "anima29_turbo", force=True)
            self.assertEqual(svc.config["animaflow_cfg"], "1.0")
            self.assertEqual(svc.config["animaflow_steps"], "8")

        asyncio.run(run())

    def test_legacy_animatool_config_is_migrated_without_runtime_aliases(self):
        from telegram_comfyui_selfie import TelegramComfyUIService

        root = make_project_temp_dir("animaflow_config_migration")
        config_path = root / "config.json"
        config_path.write_text(json.dumps({
            "image_backend": "animatool",
            "animatool_workflow": "turbo_v1",
            "animatool_turbo_cfg": "0.9",
            "animatool_turbo_steps": "11",
            "animatool_filename_prefix": "legacy",
        }), encoding="utf-8")

        svc = TelegramComfyUIService(config_path, root / "state.json")

        self.assertTrue(svc.config["animaflow_enabled"])
        self.assertEqual(svc.config["image_backend"], "animaflow")
        self.assertEqual(svc.config["animaflow_workflow"], "turbo_v1")
        self.assertEqual(svc.config["animaflow_cfg"], "0.9")
        self.assertEqual(svc.config["animaflow_steps"], "11")
        self.assertEqual(svc.config["animaflow_filename_prefix"], "legacy")
        self.assertFalse(any(key.startswith("animatool_") for key in svc.config))

    def test_legacy_encounter_probability_migrates_to_trigger_strength(self):
        from telegram_comfyui_selfie import TelegramComfyUIService

        root = make_project_temp_dir("encounter_strength_config_migration")
        config_path = root / "config.json"
        config_path.write_text(json.dumps({
            "cross_world_encounter_chance": "0.8",
        }), encoding="utf-8")

        svc = TelegramComfyUIService(config_path, root / "state.json")

        self.assertEqual(svc.config["cross_world_encounter_trigger_strength"], "high")
        self.assertEqual(svc._encounter_trigger_strength(), "high")
        self.assertNotIn("cross_world_encounter_chance", svc.config)

    def test_web_save_normalizes_encounter_strength_and_clears_decision_throttle(self):
        from telegram_comfyui_selfie.webui_models import api_save_config

        async def run():
            svc = self.make_service()
            svc._encounter_trigger_next_checks = {"pair": 9999999999.0}
            response = await api_save_config(JsonRequest(svc, {
                "values": {
                    "cross_world_encounter_trigger_strength": "高",
                    "cross_world_pairs": "1001:小艾 = 2002:铃音",
                },
            }))

            self.assertEqual(response.status, 200)
            self.assertEqual(svc.config["cross_world_encounter_trigger_strength"], "high")
            self.assertIsInstance(svc.config["cross_world_pairs"], str)
            self.assertEqual(svc._cross_world_pairs()[0]["b"]["character"], "铃音")
            self.assertEqual(svc._encounter_trigger_next_checks, {})

        asyncio.run(run())

    def test_late_cast_failure_does_not_apply_earlier_fields(self):
        from telegram_comfyui_selfie.webui_models import api_save_config

        async def run():
            svc = self.make_service()
            before_config = copy.deepcopy(svc.config)
            before_file = svc.config_path.read_bytes()
            request = JsonRequest(svc, {
                "values": {
                    "web_admin_username": "changed-before-error",
                    "push_continuity_hours": "not-an-int",
                }
            })

            response = await api_save_config(request)
            data = json.loads(response.text)

            self.assertEqual(response.status, 400)
            self.assertFalse(data["ok"])
            self.assertIn("push_continuity_hours", data["error"])
            self.assertEqual(svc.config, before_config)
            self.assertEqual(svc.config_path.read_bytes(), before_file)

        asyncio.run(run())

    def test_non_finite_and_cross_field_values_are_rejected_before_save(self):
        from telegram_comfyui_selfie.webui_models import api_save_config

        async def run():
            svc = self.make_service()
            before_config = copy.deepcopy(svc.config)
            before_file = svc.config_path.read_bytes()
            cases = (
                ({"chat_llm_temperature": "NaN"}, "有限数值"),
                ({
                    "post_chat_push_delay_min_minutes": "20",
                    "post_chat_push_delay_max_minutes": "10",
                }, "不能大于"),
            )
            for values, expected_error in cases:
                with self.subTest(values=values):
                    response = await api_save_config(JsonRequest(svc, {"values": values}))
                    data = json.loads(response.text)
                    self.assertEqual(response.status, 400)
                    self.assertIn(expected_error, data["error"])
                    self.assertEqual(svc.config, before_config)
                    self.assertEqual(svc.config_path.read_bytes(), before_file)

        asyncio.run(run())

    def test_replace_failure_rolls_back_runtime_and_keeps_original_file(self):
        svc = self.make_service()
        before_config = copy.deepcopy(svc.config)
        before_file = svc.config_path.read_bytes()
        svc.config["location"] = "不会落盘的城市"

        with patch("telegram_comfyui_selfie.state_runtime.os.replace", side_effect=OSError("replace failed")):
            with self.assertRaisesRegex(OSError, "replace failed"):
                svc.save_config()

        self.assertEqual(svc.config, before_config)
        self.assertEqual(svc.config_path.read_bytes(), before_file)
        self.assertEqual(list(svc.config_path.parent.glob(f".{svc.config_path.name}.*.tmp")), [])

    def test_web_replace_failure_returns_error_without_runtime_mutation(self):
        from telegram_comfyui_selfie.webui_models import api_save_config

        async def run():
            svc = self.make_service()
            before_config = copy.deepcopy(svc.config)
            before_file = svc.config_path.read_bytes()
            request = JsonRequest(svc, {"values": {"web_admin_username": "not-persisted"}})

            with patch("telegram_comfyui_selfie.state_runtime.os.replace", side_effect=OSError("replace failed")):
                response = await api_save_config(request)

            self.assertEqual(response.status, 500)
            self.assertIn("配置保存失败", json.loads(response.text)["error"])
            self.assertEqual(svc.config, before_config)
            self.assertEqual(svc.config_path.read_bytes(), before_file)
            self.assertEqual(list(svc.config_path.parent.glob(f".{svc.config_path.name}.*.tmp")), [])

        asyncio.run(run())

    def test_json_and_yaml_saves_use_same_directory_atomic_replace(self):
        from telegram_comfyui_selfie import TelegramComfyUIService
        from telegram_comfyui_selfie.config_store import flatten_config, load_simple_yaml

        real_fsync = os.fsync
        real_replace = os.replace
        for suffix in (".json", ".yml"):
            with self.subTest(suffix=suffix):
                root = make_project_temp_dir(f"atomic_config_{suffix[1:]}")
                config_path = root / f"config{suffix}"
                svc = TelegramComfyUIService(config_path, root / "state.json")
                svc.config["location"] = f"atomic-{suffix[1:]}"

                with (
                    patch("telegram_comfyui_selfie.state_runtime.os.fsync", wraps=real_fsync) as fsync_mock,
                    patch("telegram_comfyui_selfie.state_runtime.os.replace", wraps=real_replace) as replace_mock,
                ):
                    svc.save_config()

                fsync_mock.assert_called_once()
                replace_mock.assert_called_once()
                temp_path, target_path = replace_mock.call_args.args
                self.assertEqual(Path(temp_path).parent, config_path.parent)
                self.assertEqual(Path(target_path), config_path)
                self.assertEqual(list(config_path.parent.glob(f".{config_path.name}.*.tmp")), [])
                if suffix == ".json":
                    saved = json.loads(config_path.read_text(encoding="utf-8"))
                else:
                    saved = flatten_config(load_simple_yaml(config_path))
                self.assertEqual(saved["location"], f"atomic-{suffix[1:]}")

    def test_concurrent_web_saves_rebase_under_async_lock(self):
        from telegram_comfyui_selfie.webui_models import api_save_config

        async def run():
            svc = self.make_service()
            first = JsonRequest(svc, {"values": {"web_admin_username": "serial-user"}})
            second = JsonRequest(svc, {"values": {"web_public_host": "https://example.test"}})

            responses = await asyncio.gather(api_save_config(first), api_save_config(second))

            self.assertTrue(all(response.status == 200 for response in responses))
            self.assertEqual(svc.config["web_admin_username"], "serial-user")
            self.assertEqual(svc.config["web_public_host"], "https://example.test")
            persisted = json.loads(svc.config_path.read_text(encoding="utf-8"))
            self.assertEqual(persisted["web_admin_username"], "serial-user")
            self.assertEqual(persisted["web_public_host"], "https://example.test")

        asyncio.run(run())


class ConfigStoreTestCase(unittest.TestCase):
    """config_store YAML 解析器测试。"""

    def test_load_nested_model_profiles(self):
        from telegram_comfyui_selfie.config_store import load_simple_yaml, flatten_config

        yml = """
models:
  default_chat_model_profile: "deepseek-pro"
  global_model_profiles:
    deepseek-pro:
      name: "DeepSeek V4 Pro"
      api_key: "k"
      base_url: "https://opencode.ai/zen/go/v1"
      model: "deepseek-v4-pro"
      timeout: 300
      disable_thinking: false
      thinking_fixed: true
    glm:
      name: "GLM 5.2"
      api_key: "k"
      base_url: "https://opencode.ai/zen/go/v1"
      model: "glm-5.2"
      timeout: 300
      disable_thinking: true
      thinking_fixed: true
""".strip()
        path = Path(self.make_temp_dir()) / "config.yml"
        path.write_text(yml, encoding="utf-8")
        flat = flatten_config(load_simple_yaml(path))
        self.assertEqual(set(flat["global_model_profiles"].keys()), {"deepseek-pro", "glm"})
        self.assertTrue(flat["global_model_profiles"]["deepseek-pro"]["thinking_fixed"])
        self.assertTrue(flat["global_model_profiles"]["glm"]["disable_thinking"])

    def test_yaml_roundtrip_preserves_nested_dicts_and_literal_blocks(self):
        from telegram_comfyui_selfie.config_store import load_simple_yaml, flatten_config, dump_simple_yaml

        yml = """
role_defaults:
  outfit_keywords: |
    dress
    shirt
  current_style: "@00 gx4"
models:
  global_model_profiles:
    glm:
      name: "GLM 5.2"
      disable_thinking: true
""".strip()
        base = Path(self.make_temp_dir())
        path = base / "config.yml"
        path.write_text(yml, encoding="utf-8")
        loaded = load_simple_yaml(path)
        dumped = dump_simple_yaml(flatten_config(loaded))
        (base / "config2.yml").write_text(dumped, encoding="utf-8")
        rt = load_simple_yaml(base / "config2.yml")
        self.assertEqual(
            flatten_config(loaded)["global_model_profiles"],
            flatten_config(rt)["global_model_profiles"],
        )
        self.assertIn("\n", flatten_config(rt)["outfit_keywords"])

    def make_temp_dir(self) -> str:
        return str(make_project_temp_dir("config"))
