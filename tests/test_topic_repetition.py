from __future__ import annotations

import asyncio
import json
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock

from telegram_comfyui_selfie import session_schema
from telegram_comfyui_selfie.life_plan import LIFE_EVENT_TEXT_LIMIT
from telegram_comfyui_selfie.memory import memory_near_duplicate
from telegram_comfyui_selfie.photo_sharing import (
    PhotoContentSkipped,
    blocked_objects,
    cooled_objects,
    entry_push_source,
    is_scene_phrase_object,
    photo_repeat_reason,
    record_topic_control,
    subject_object,
    unanswered_push_count,
)
from telegram_comfyui_selfie.prompt_layout import strip_directive_sections
from tests.support import ServiceFixtureMixin


def _push_entry(
    caption: str, *, hours_ago: float, objects: list[str] | None = None, scene: str = "",
    subject: str = "", source: str = "scheduled",
) -> dict:
    return {
        "ts": time.time() - hours_ago * 3600,
        "caption": caption,
        "scene": scene or f"scene for {caption}",
        "topic": caption[:8],
        "direction": "independent",
        "push_source": source,
        "photo_brief": {"topic_key": caption[:12], "mentioned_objects": list(objects or []), "main_subject": subject},
    }


class TopicRepetitionTestCase(ServiceFixtureMixin, unittest.TestCase):
    """推送话题反复出现的回归测试：来源标记、物件冷却、用户收口、推送节奏与上下文清理。"""

    # ---- 推送文案不作为 dream/记忆/摘要的事实来源 ----
    def test_store_formatter_collapses_unanswered_push_captions(self):
        svc = self.make_service()
        messages = [
            {"role": "user", "content": "我出门了"},
            {"role": "assistant", "content": "路上小心"},
            {"role": "system", "content": "照片记录：A bowl of green grapes on the table."},
            {"role": "assistant", "content": "青葡萄剥好搁碗里了，你回来直接吃", "origin": "push"},
            {"role": "system", "content": "照片记录：The same bowl, still full."},
            {"role": "assistant", "content": "那碗青葡萄还是满的", "origin": "push"},
        ]

        dialog = svc._format_store_messages(messages, limit_chars=None, roles={"user", "assistant"})
        self.assertIn("路上小心", dialog)
        self.assertNotIn("青葡萄", dialog)
        self.assertIn("主动发了 2 条照片分享，用户没有回应", dialog)

        full = svc._format_store_messages(messages, limit_chars=None)
        self.assertNotIn("green grapes", full)
        self.assertNotIn("still full", full)

        replied = messages + [{"role": "user", "content": "刚看到，葡萄甜吗"}]
        dialog = svc._format_store_messages(replied, limit_chars=None, roles={"user", "assistant"})
        self.assertIn("那碗青葡萄还是满的", dialog)
        self.assertNotIn("你回来直接吃", dialog)
        self.assertIn("另外主动发了 1 条照片分享", dialog)
        full = svc._format_store_messages(replied, limit_chars=None)
        self.assertIn("still full", full)
        self.assertNotIn("green grapes", full)

    def test_push_caption_origin_is_persisted_in_sqlite(self):
        svc = self.make_service()
        sid = "telegram:1"
        key = svc._context_character_key(sid)
        svc.app_store.append_messages(sid, key, [
            {"role": "user", "content": "早"},
            {"role": "assistant", "content": "青葡萄剥好了", "origin": "push"},
        ])
        rows = svc.app_store.list_messages(sid, key)
        self.assertEqual([row["origin"] for row in rows], ["", "push"])
        dialog = svc._format_store_messages(rows, limit_chars=None, roles={"user", "assistant"})
        self.assertNotIn("青葡萄", dialog)

    def test_outbound_llm_messages_drop_internal_fields(self):
        svc = self.make_service()
        cleaned = svc._strip_internal_message_fields([
            {"role": "assistant", "content": "hi", "origin": "push", "_note": 1},
            {"role": "user", "content": "yo"},
        ])
        self.assertEqual(cleaned, [{"role": "assistant", "content": "hi"}, {"role": "user", "content": "yo"}])

    # ---- 话题决策 ----
    def test_direction_context_excludes_push_captions_and_forces_independent(self):
        async def run():
            svc = self.make_service()
            sid = "telegram:1"
            svc.config.update({"image_llm_api_key": "k", "image_llm_model": "m", "image_llm_api_base": "u"})
            state = svc._get_session_state(sid)
            session_schema.set_chat_history(state, [
                {"role": "user", "content": "我出门了"},
                {"role": "assistant", "content": "路上小心"},
                {"role": "assistant", "content": "青葡萄剥好搁碗里了", "origin": "push"},
            ])
            session_schema.set_last_message_time(state, time.time() - 5 * 3600)
            session_schema.set_recent_push_topics(state, [
                _push_entry("青葡萄剥好搁碗里了", hours_ago=4),
                _push_entry("阳台被子晒上了", hours_ago=2),
            ])
            svc._call_llm = AsyncMock(return_value=json.dumps({
                "topic_mode": "dialogue",
                "topic_guides": [{"source": "dialogue", "guide": "剥好的那碗青葡萄你还没碰"}],
                "reason": "承接对话",
            }, ensure_ascii=False))

            decision = await svc._decide_push_topic_direction(
                sid, "normal", state, datetime.now(timezone.utc),
            )

            prompt = svc._call_llm.await_args.args[1]
            self.assertIn("- user: 我出门了", prompt)
            self.assertIn("- assistant: 路上小心", prompt)
            self.assertNotIn("- assistant: 青葡萄剥好搁碗里了", prompt)
            self.assertEqual(decision["topic_direction"], "independent")
            self.assertIn("改为 independent", decision["reason"])
            self.assertFalse(any("青葡萄" in guide for guide in decision["topic_guides"]))

        asyncio.run(run())

    def test_cooled_object_guides_are_dropped(self):
        async def run():
            svc = self.make_service()
            sid = "telegram:1"
            svc.config.update({"image_llm_api_key": "k", "image_llm_model": "m", "image_llm_api_base": "u"})
            state = svc._get_session_state(sid)
            session_schema.set_recent_push_topics(state, [
                _push_entry("青葡萄洗了一碗", hours_ago=30, objects=["青葡萄"]),
                _push_entry("葡萄剥好搁碗里了", hours_ago=10, objects=["青葡萄", "碗"]),
            ])
            self.assertIn("青葡萄", cooled_objects(state))
            svc._call_llm = AsyncMock(return_value=json.dumps({
                "topic_mode": "independent",
                "topic_guides": [
                    {"source": "life", "guide": "青葡萄剥好搁碗里一整天了"},
                    {"source": "life", "guide": "阳台被子收回来了，晒得很松"},
                ],
                "reason": "生活线",
            }, ensure_ascii=False))

            decision = await svc._decide_push_topic_direction(sid, "normal", state, datetime.now(timezone.utc))

            self.assertEqual(decision["topic_guides"], ["阳台被子收回来了，晒得很松"])
            self.assertIn("近期反复出现或用户已收口的物件", svc._call_llm.await_args.args[1])

        asyncio.run(run())

    def test_user_mention_releases_object_cooldown(self):
        svc = self.make_service()
        state = svc._get_session_state("telegram:1")
        session_schema.set_recent_push_topics(state, [
            _push_entry("青葡萄洗了一碗", hours_ago=30, objects=["青葡萄"]),
            _push_entry("葡萄剥好了", hours_ago=10, objects=["青葡萄"]),
        ])
        self.assertEqual(cooled_objects(state), ["青葡萄"])
        session_schema.set_chat_history(state, [{"role": "user", "content": "葡萄甜不甜？再剥点"}])
        self.assertEqual(cooled_objects(state), [])

    def test_photo_repeat_reason_rejects_cooled_object(self):
        svc = self.make_service()
        state = svc._get_session_state("telegram:1")
        session_schema.set_recent_push_topics(state, [
            _push_entry("青葡萄洗了一碗", hours_ago=30, objects=["青葡萄"]),
            _push_entry("晾衣绳的结重打了，青葡萄剥好了", hours_ago=10, objects=["晾衣绳"]),
        ])
        reason = photo_repeat_reason({"scene": "a sunny balcony", "caption": "葡萄还剩半碗，汤也温着"}, state)
        self.assertIn("青葡萄", reason)
        self.assertEqual(photo_repeat_reason({"scene": "a sunny balcony", "caption": "楼下新开了家面馆"}, state), "")

    def test_waiting_motive_blocked_after_three_unanswered_pushes(self):
        svc = self.make_service()
        state = svc._get_session_state("telegram:1")
        plan = {"scene": "kitchen table", "caption": "汤热好了，你再不回来我可要自己喝了"}
        self.assertEqual(photo_repeat_reason(plan, state), "")
        session_schema.set_last_message_time(state, time.time() - 20 * 3600)
        session_schema.set_recent_push_topics(state, [
            _push_entry(f"推送{i}", hours_ago=18 - i * 4) for i in range(3)
        ])
        self.assertIn("连续多条推送没有回复", photo_repeat_reason(plan, state))

    # ---- 用户收口 ----
    def test_closure_phrases_create_topic_controls(self):
        cases = {
            "葡萄吃完了，走了": "葡萄",
            "葡萄怎么还没吃完": "葡萄",
            "那碗青葡萄都吃完了": "青葡萄",
            "怎么又是葡萄": "葡萄",
            "薄荷糖用完了": "薄荷糖",
        }
        for text, needle in cases.items():
            state: dict = {}
            control = record_topic_control(state, text)
            self.assertIsNotNone(control, text)
            self.assertEqual(control["needle"], needle, text)
            self.assertGreater(control["until"], time.time())
        for text in ("葡萄还没吃完", "我吃完饭了", "今天天气不错", "你怎么还不睡"):
            self.assertIsNone(record_topic_control({}, text), text)

    def test_user_closure_skips_today_life_events_and_blocks_push(self):
        svc = self.make_service()
        sid = "telegram:1"
        key = svc._life_plan_character_key(sid)
        today = svc._life_today_date(sid)
        svc._save_life_plan_payload(sid, key, {
            "long_goals": [],
            "mid_goals": [],
            "today": {"date": today, "texture": "", "events": [
                {"id": "e1", "time_hint": "afternoon", "text": "把青葡萄剥好搁碗里", "place_key": "home", "status": "planned"},
                {"id": "e2", "time_hint": "evening", "text": "去超市买米", "place_key": "supermarket", "status": "planned"},
            ]},
        })

        svc._append_chat_history_messages(sid, [{"role": "user", "content": "葡萄吃完了，走了"}])

        events = svc._load_life_plan_row(sid)["payload"]["today"]["events"]
        status = {event["text"]: event["status"] for event in events}
        self.assertEqual(status["把青葡萄剥好搁碗里"], "skipped")
        self.assertEqual(status["去超市买米"], "planned")
        state = svc._get_session_state(sid)
        self.assertIn("葡萄", blocked_objects(state))
        self.assertEqual(
            photo_repeat_reason({"scene": "table", "caption": "葡萄又剥了一碗"}, state),
            "用户已结束或暂缓这个话题",
        )
        self.assertNotIn("青葡萄", svc._life_plan_push_context(sid))

    # ---- 推送节奏 ----
    def test_normal_push_skipped_while_user_is_still_chatting(self):
        async def run():
            svc = self.make_service()
            sid = "telegram:1"
            state = svc._get_session_state(sid)
            session_schema.set_last_interaction(state, time.time() - 45 * 60)
            session_schema.set_last_message_time(state, time.time() - 45 * 60)
            svc._run_dream = AsyncMock()
            with self.assertRaises(PhotoContentSkipped) as ctx:
                await svc._sched_fire(sid, datetime.now(timezone.utc), mode_override="normal")
            self.assertEqual(ctx.exception.code, "conversation_active")
            svc._run_dream.assert_not_awaited()
            diagnostics = session_schema.get_push_diagnostics(svc._get_session_state(sid))
            self.assertEqual(diagnostics[-1]["reason"], "conversation_active")
            session_schema.set_last_message_time(state, time.time() - 3 * 3600)
            self.assertEqual(svc._push_conversation_busy_reason(state), "")

        asyncio.run(run())

    def test_unanswered_push_backoff_levels(self):
        svc = self.make_service()
        state = svc._get_session_state("telegram:1")
        session_schema.set_last_message_time(state, time.time() - 60 * 3600)

        session_schema.set_recent_push_topics(state, [_push_entry(f"p{i}", hours_ago=10 - i * 4.5) for i in range(3)])
        self.assertIn("4 小时", svc._unanswered_push_backoff_reason(state))
        session_schema.set_recent_push_topics(state, [_push_entry(f"p{i}", hours_ago=20 - i * 5) for i in range(3)])
        self.assertEqual(svc._unanswered_push_backoff_reason(state), "")

        session_schema.set_recent_push_topics(state, [_push_entry(f"p{i}", hours_ago=40 - i * 7) for i in range(6)])
        self.assertIn("8 小时", svc._unanswered_push_backoff_reason(state))
        session_schema.set_recent_push_topics(state, [_push_entry(f"p{i}", hours_ago=45 - i * 6) for i in range(6)])
        self.assertEqual(svc._unanswered_push_backoff_reason(state), "")

        session_schema.set_recent_push_topics(state, [_push_entry(f"p{i}", hours_ago=58 - i * 5) for i in range(9)])
        self.assertIn("只保留早安", svc._unanswered_push_backoff_reason(state))

        session_schema.set_last_message_time(state, time.time())
        self.assertEqual(svc._unanswered_push_backoff_reason(state), "")

    def test_normal_push_raises_unanswered_backoff(self):
        async def run():
            svc = self.make_service()
            sid = "telegram:1"
            state = svc._get_session_state(sid)
            session_schema.set_last_interaction(state, time.time() - 3 * 86400)
            session_schema.set_last_message_time(state, time.time() - 3 * 86400)
            session_schema.set_recent_push_topics(state, [_push_entry(f"p{i}", hours_ago=60 - i * 6) for i in range(9)])
            svc._run_dream = AsyncMock()
            with self.assertRaises(PhotoContentSkipped) as ctx:
                await svc._sched_fire(sid, datetime.now(timezone.utc), mode_override="normal")
            self.assertEqual(ctx.exception.code, "unanswered_backoff")

        asyncio.run(run())

    # ---- 聊天上下文 ----
    def test_object_repeat_reminder_in_dynamic_tail(self):
        svc = self.make_service()
        sid = "telegram:1"
        state = svc._get_session_state(sid)
        session_schema.set_recent_push_topics(state, [_push_entry("葡萄剥好了", hours_ago=3, objects=["葡萄"])])
        session_schema.set_chat_history(state, [
            {"role": "user", "content": "在吗"},
            {"role": "assistant", "content": "在，桌上葡萄还剩半碗"},
            {"role": "assistant", "content": "葡萄剥好了", "origin": "push"},
        ])

        tail = svc._build_chat_messages(sid, "今天好累")[-2]["content"]
        self.assertIn("话题提醒", tail)
        self.assertIn("葡萄", tail)

        tail = svc._build_chat_messages(sid, "葡萄还有吗")[-2]["content"]
        self.assertNotIn("话题提醒", tail)

        record_topic_control(state, "葡萄吃完了")
        tail = svc._build_chat_messages(sid, "今天好累")[-2]["content"]
        self.assertIn("结束了或不想再听", tail)

    def test_photo_record_scene_is_truncated_and_stable(self):
        svc = self.make_service()
        sid = "telegram:1"
        first = "A girl sits by the window holding a bowl of green grapes."
        long_scene = first + " " + " ".join(["Soft afternoon light spills over the wooden table and the curtains sway."] * 12)
        svc._record_sent_photo(sid, long_scene, "给你看一眼", view="selfie", source_description="意图: 窗边")
        record = session_schema.get_chat_history(svc._get_session_state(sid))[-1]["content"]
        self.assertTrue(record.startswith("照片记录："))
        self.assertIn(first, record)
        self.assertIn("配文：给你看一眼", record)
        self.assertLess(len(record), 400)

        legacy = {"role": "system", "content": f"照片记录：{long_scene}（自拍；意图: 窗边）｜配文：好"}
        rendered = svc._compact_system_history_message(legacy)["content"]
        self.assertLess(len(rendered), 400)
        self.assertTrue(rendered.endswith("（自拍；意图: 窗边）｜配文：好"))
        self.assertEqual(rendered, svc._compact_system_history_message(legacy)["content"])

    def test_history_summary_directive_sections_are_removed(self):
        text = "**关系/剧情惯性**\n稳定同居\n\n**未解事件**\n- 十月归来\n\n**新一天演绎提示**\n可用钩子：葡萄可复用"
        self.assertEqual(strip_directive_sections(text), "**关系/剧情惯性**\n稳定同居\n\n**未解事件**\n- 十月归来")
        svc = self.make_service()
        sid = "telegram:1"
        svc.app_store.upsert_character_history_summary(sid, svc._context_character_key(sid), text)
        packed = "\n".join(str(m.get("content") or "") for m in svc._build_chat_messages(sid, "你好"))
        self.assertIn("稳定同居", packed)
        self.assertNotIn("可用钩子", packed)

    def test_history_summary_prompt_limits_unresolved_items(self):
        async def run():
            svc = self.make_service()
            sid = "telegram:1"
            key = svc._context_character_key(sid)
            svc.config["user_log_enabled"] = False
            svc.has_llm_config = lambda purpose, session_id="": purpose == "chat"
            svc.app_store.upsert_character_history_summary(
                sid, key, "## 关系\n稳定\n## 新一天演绎提示\n可用钩子：葡萄可复用",
            )
            captured = {}

            async def fake_call_llm(system, user, **kwargs):
                captured.setdefault("system", system)
                captured.setdefault("user", user)
                return "关系/剧情惯性：稳定。"

            svc._call_llm = fake_call_llm
            await svc._generate_character_history_summary(sid, key, [{"diary_date": "2026-09-20", "content": "日记"}])

            self.assertIn("「未解事件」只收用户参与的约定", captured["system"])
            self.assertIn("最多 4 条", captured["system"])
            self.assertNotIn("可用钩子", captured["user"])

        asyncio.run(run())

    def test_chat_final_tool_args_json_is_retried_not_sent(self):
        async def run():
            svc = self.make_service()
            svc.config.update({"chat_llm_api_key": "k", "chat_llm_model": "m", "chat_llm_api_base": "http://x"})
            sid = "telegram:1"
            calls = []

            async def fake_msgs(messages, tools=None, tool_choice=None, **kw):
                calls.append(kw.get("tag"))
                if len(calls) == 1:
                    return {"choices": [{"message": {"content": "", "tool_calls": [
                        {"id": "t1", "function": {"name": "change_appearance", "arguments": json.dumps({"items": []})}}
                    ]}}]}
                if len(calls) == 2:
                    return {"choices": [{"message": {"content": '[{"action": "wear", "slot": "legwear", "tags": "white stockings"}]'}}]}
                return {"choices": [{"message": {"content": "「换好了。」"}}]}

            svc._call_llm_messages = fake_msgs
            svc._execute_tool_call = AsyncMock(return_value="衣橱已更新")
            svc._ensure_life_profile = AsyncMock(return_value={})
            svc._update_character_place_from_text = AsyncMock()
            svc._extract_long_term_memories = AsyncMock()
            svc._judge_image_moment = AsyncMock(return_value=None)

            reply = await svc.run_roleplay_chat(1, sid, "换一双白丝")

            self.assertEqual(reply, "「换好了。」")
            self.assertEqual(calls, ["chat", "chat-final", "chat-final-retry"])
            history = session_schema.get_chat_history(svc._get_session_state(sid))
            self.assertFalse(any('"action"' in str(m.get("content")) for m in history))

        asyncio.run(run())

    def test_annoyed_closure_needles_strip_particles(self):
        """「又来X」不是收口信号；捕获组带的语气词必须剥掉，否则 needle 命不中真实物件。"""
        for text in ("又来客人了", "妹妹又来电话了", "又来晚了", "外面又下雨了", "今天又加班"):
            self.assertIsNone(record_topic_control({}, text), text)

        cases = {
            "怎么又是葡萄了": "葡萄",
            "又是葡萄啊": "葡萄",
            "又提那件衣服": "衣服",
            "又在说薄荷糖了": "薄荷糖",
        }
        for text, needle in cases.items():
            control = record_topic_control({}, text)
            self.assertIsNotNone(control, text)
            self.assertEqual(control["needle"], needle, text)

        svc = self.make_service()
        state = svc._get_session_state("telegram:1")
        self.assertIsNone(record_topic_control(state, "又来客人了"))
        self.assertFalse(state.get("photo_topic_controls"))

    def test_scene_phrase_subject_does_not_enter_object_pool(self):
        self.assertEqual(subject_object("餐桌上的早餐"), "")
        self.assertEqual(subject_object("窗边的少女"), "")
        self.assertEqual(subject_object("雨后阳台"), "")
        self.assertEqual(subject_object("青葡萄"), "青葡萄")
        self.assertEqual(subject_object("毛绒玩具"), "毛绒玩具")
        self.assertEqual(subject_object("外套"), "外套")
        self.assertTrue(is_scene_phrase_object("餐桌上的早餐"))
        self.assertFalse(is_scene_phrase_object("外套"))

        svc = self.make_service()
        state = svc._get_session_state("telegram:1")
        session_schema.set_recent_push_topics(state, [
            _push_entry("早餐摆上桌", hours_ago=30, subject="餐桌上的早餐"),
            _push_entry("早餐又摆了一次", hours_ago=10, subject="餐桌上的早餐"),
        ])
        self.assertEqual(cooled_objects(state), [])
        self.assertEqual(photo_repeat_reason({"scene": "阳台的早晨", "caption": "早餐还热着"}, state), "")

        session_schema.set_recent_push_topics(state, [
            _push_entry("晾衣绳的结重打了", hours_ago=30, subject="晾衣绳"),
            _push_entry("晾衣绳又松了", hours_ago=10, subject="晾衣绳"),
        ])
        self.assertIn("晾衣绳", cooled_objects(state))

    def test_unanswered_backoff_ignores_manual_and_followup_pushes(self):
        svc = self.make_service()
        state = svc._get_session_state("telegram:1")
        session_schema.set_last_message_time(state, time.time() - 60 * 3600)
        session_schema.set_recent_push_topics(state, [
            _push_entry(f"手动{i}", hours_ago=20 - i, source="manual") for i in range(3)
        ] + [
            _push_entry(f"续场{i}", hours_ago=12 - i, source="followup") for i in range(3)
        ])
        self.assertEqual(unanswered_push_count(state), 0)
        self.assertEqual(svc._unanswered_push_backoff_reason(state), "")

        session_schema.set_recent_push_topics(state, [
            _push_entry(f"自动{i}", hours_ago=10 - i * 4.5, source="scheduled") for i in range(3)
        ])
        self.assertEqual(unanswered_push_count(state), 3)
        self.assertIn("4 小时", svc._unanswered_push_backoff_reason(state))

    def test_push_topic_log_records_push_source(self):
        svc = self.make_service()
        sid = "telegram:1"
        session_schema.set_last_message_time(svc._get_session_state(sid), time.time() - 30 * 3600)
        svc._append_push_topic(sid, "手动推送文案", "scene", "independent", push_source="manual")
        svc._append_push_topic(sid, "续场推送文案", "scene", "dialogue", push_source="followup")
        svc._append_push_topic(sid, "自动推送文案", "scene", "life")
        entries = session_schema.get_recent_push_topics(svc._get_session_state(sid))
        self.assertEqual(
            [entry_push_source(entry) for entry in entries],
            ["manual", "followup", "scheduled"],
        )
        self.assertEqual(unanswered_push_count(svc._get_session_state(sid)), 1)

    # ---- 生活线与记忆 ----
    def test_life_plan_goals_and_events_keep_single_matter(self):
        svc = self.make_service()
        goal = svc._normalize_life_goal(
            {"text": "晨间照旧但收口：出门前翻领口、双环扣按死一遍、薄荷糖最外格补满、青葡萄剥好搁碗；晾衣绳旧死扣已剪",
             "parent_id": "l1", "progress_note": "汤照温、蛋照卧两颗、葡萄照剥；日子照过"},
            prefix="m", today_date="2026-09-23", existing=[],
        )
        self.assertEqual(goal["text"], "晨间照旧但收口：出门前翻领口")
        self.assertEqual(goal["progress_note"], "汤照温")
        event = svc._normalize_life_event(
            {"text": "出门前双环扣按死一遍、玉翻正面、糖罐最外格搁两粒；被子翻出来晒上", "time_hint": "morning"},
            today_date="2026-09-23", existing=[],
        )
        self.assertEqual(event["text"], "出门前双环扣按死一遍")
        self.assertLessEqual(len(event["text"]), LIFE_EVENT_TEXT_LIMIT)

    def test_contained_duplicate_memory_is_merged_without_losing_details(self):
        svc = self.make_service()
        sid = "telegram:1"
        first = svc.memory.add_memory(sid, "preference", "狐雪要求阿狼每天帮她揉耳朵", character="狐雪")
        second = svc.memory.add_memory(sid, "preference", "狐雪要求阿狼每天帮她揉耳朵，尤其是耳根", character="狐雪")
        self.assertEqual(first, second)
        rows = svc.memory.list_memories(sid, character="狐雪")
        self.assertEqual([row["summary"] for row in rows], ["狐雪要求阿狼每天帮她揉耳朵，尤其是耳根"])
        a = svc.memory.add_memory(sid, "event", "兔酱9月20日来家里住八天", character="狐雪")
        b = svc.memory.add_memory(sid, "event", "兔酱9月21日来家里住八天", character="狐雪")
        self.assertNotEqual(a, b)
        self.assertFalse(memory_near_duplicate("待重写旧记忆 0", "待重写旧记忆 1"))


if __name__ == "__main__":
    unittest.main()
