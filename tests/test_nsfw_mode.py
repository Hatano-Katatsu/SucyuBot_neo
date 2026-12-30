from __future__ import annotations

import asyncio
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock

from telegram_comfyui_selfie import session_schema
from telegram_comfyui_selfie.image_planning import plan_roleplay_image
from tests.support import ServiceFixtureMixin


class NsfwModeTestCase(ServiceFixtureMixin, unittest.TestCase):
    @staticmethod
    def _enable(svc, sid: str, purity: int = 10):
        state = svc._get_session_state(sid)
        session_schema.set_character_value(state, "custom_character", "角色")
        session_schema.set_character_value(state, "custom_scheduled_persona", "自信、主动。")
        session_schema.set_character_value(state, "nsfw_mode", True)
        session_schema.set_character_value(state, "purity", purity)
        session_schema.set_character_value(state, "purity_user_set", True)
        return state

    def test_character_card_roundtrip_and_safety(self):
        svc = self.make_service()
        sid = "telegram:nsfw-card"
        state = self._enable(svc, sid, 10)

        self.assertTrue(svc._nsfw_mode_enabled(sid))
        self.assertEqual(svc._get_effective_safety(sid)["tag"], "explicit")
        self.assertEqual(svc._ntr_story_ratio(-1), 1.0)
        self.assertEqual(svc._ntr_story_ratio(10), 0.0)
        self.assertAlmostEqual(svc._ntr_story_ratio(0), 10 / 11)

        exported = svc._character_export_payload(state)
        restored = {}
        svc._apply_character_payload(restored, exported)
        self.assertIs(session_schema.get_character_value(restored, "nsfw_mode"), True)
        self.assertEqual(session_schema.get_character_value(restored, "purity"), 10)

        svc._apply_selected_character_payload(state, {
            "character": "旧版角色",
            "persona": "没有 NSFW 字段的旧角色卡",
        })
        self.assertIsNone(session_schema.get_character_value(state, "nsfw_mode"))
        self.assertFalse(svc._nsfw_mode_enabled(sid))

    def test_chat_prompt_and_image_judge_become_proactive(self):
        async def run():
            svc = self.make_service()
            sid = "telegram:nsfw-chat"
            state = self._enable(svc, sid, 10)
            joined = "\n".join(m.get("content", "") for m in svc._build_chat_messages(sid, "今天想聊什么"))

            self.assertIn("<nsfw>", joined)
            self.assertIn("<sys>", joined)
            self.assertNotIn("<read>", joined)
            self.assertIn("NTR 剧情占 0.0%，纯爱剧情占 100.0%", joined)
            self.assertIn("积极响应", joined)
            self.assertIn("配合安排", joined)
            self.assertEqual(svc._chat_image_min_gap(sid, "频繁"), 1)

            svc.has_llm_config = lambda purpose, session_id="": purpose == "image"
            session_schema.set_rounds_since_image(state, 3)
            svc._call_llm = AsyncMock(return_value=json.dumps({
                "send": True,
                "intent": "分享当前卧室里的裸露自拍",
                "mood": "主动推进纯爱亲密氛围",
                "view": "selfie",
            }, ensure_ascii=False))
            decision = await svc._judge_image_moment(sid, "今天想聊什么", "我想先给你看看现在的样子。")

            self.assertIsNotNone(decision)
            system = svc._call_llm.await_args.args[0]
            self.assertIn("NSFW 模式", system)
            self.assertIn("explicit", system)
            self.assertIn("不得弱化为普通自拍", system)

        asyncio.run(run())

    def test_planner_enforces_explicit_scene_and_character_subject(self):
        async def run():
            svc = self.make_service()
            sid = "telegram:nsfw-planner"
            self._enable(svc, sid, 10)
            svc.has_llm_config = lambda purpose, session_id="": purpose == "image"
            self.mock_image_planner_messages(svc, {
                "scene": "she sits at a cafe table with a cup of tea",
                "view": "selfie",
                "aspect_ratio": "2:3",
                "caption": "普通分享",
                "is_intimate": False,
                "subject_mode": "environment",
                "clothing_off": "",
            })

            plan = await plan_roleplay_image(
                svc,
                sid,
                mode="normal",
                now=datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc),
                weather_data={"desc": "晴", "temp": "20"},
            )

            self.assertIn("explicit nudity", plan["scene"])
            self.assertIn("visible genitals", plan["scene"])
            self.assertEqual(plan["clothing_off"], "completely nude")
            self.assertTrue(plan["is_intimate"])
            self.assertEqual(plan["subject_mode"], "character")
            messages = svc._call_llm_messages.await_args.args[0]
            prompt = "\n".join(str(m.get("content") or "") for m in messages)
            self.assertIn("NSFW 模式：本次最高内容目标", prompt)
            self.assertIn("避免每天重复同一组合", prompt)

        asyncio.run(run())

    def test_scheduler_uses_purity_as_story_ratio(self):
        async def run_case(purity: int, expect_ntr: bool):
            svc = self.make_service()
            sid = f"telegram:nsfw-push-{purity}"
            state = self._enable(svc, sid, purity)
            session_schema.set_last_interaction(state, 1)
            fixed_now = datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)
            svc._run_dream = AsyncMock()
            svc.ensure_life_plan_for_today = AsyncMock()
            svc._ensure_life_profile = AsyncMock(return_value={})
            svc._checkpoint_context_before_push = AsyncMock()
            svc._fetch_weather = AsyncMock(return_value={"desc": "晴", "temp": "22", "code": "113"})
            svc._decide_push_topic_direction = AsyncMock(return_value={
                "topic_direction": "life",
                "topic_guides": ["推进今天的亲密剧情。"],
                "topic_seed": "",
                "search_query": "",
            })
            svc._llm_write_scene = AsyncMock(return_value={
                "scene": "explicit nudity, visible genitals, intimate interaction",
                "caption": "露骨配文",
                "view": "third",
                "aspect_ratio": "2:3",
                "is_intimate": True,
                "partner_in_frame": expect_ntr,
                "device_in_frame": False,
                "clothing_off": "completely nude",
            })
            svc._translate_to_tags = AsyncMock(return_value="explicit prompt")
            svc._do_generate = AsyncMock(return_value=(True, [b"image"], ""))
            svc.send_photo = AsyncMock(return_value={"message_id": 1})

            ok = await svc._sched_fire(
                sid,
                fixed_now,
                mode_override="normal",
                skip_active_check=True,
            )

            self.assertTrue(ok)
            self.assertIs(svc._do_generate.await_args.kwargs["is_ntr"], expect_ntr)
            svc._fire_ntr_stage_message = AsyncMock()
            await svc._check_ntr_stage(sid, state)
            svc._fire_ntr_stage_message.assert_not_awaited()

        async def run():
            await run_case(-1, True)
            await run_case(10, False)

        asyncio.run(run())

    def test_life_plan_prompt_and_fallback_create_fresh_adult_events(self):
        async def run():
            svc = self.make_service()
            sid = "telegram:nsfw-life"
            self._enable(svc, sid, -1)
            svc.has_llm_config = lambda purpose, session_id="": purpose in {"chat", "image"}
            svc._call_life_plan_json = AsyncMock(return_value={
                "ops": [],
                "today_events": [{
                    "id": "e1",
                    "time_hint": "night",
                    "text": "在酒店房间记录第三者进入自己的瞬间",
                    "place_key": "hotel",
                    "related_mid_id": "m1",
                    "status": "planned",
                }],
            })
            previous = {
                "long_goals": [{
                    "id": "l1", "dimension": "关系", "text": "探索 NTR 剧情",
                    "motivation": "保持关系张力", "status": "active",
                }],
                "mid_goals": [{
                    "id": "m1", "parent_id": "l1", "text": "推进一个新的 NTR 场景", "status": "active",
                }],
            }

            await svc._generate_life_plan_update(
                sid,
                "角色",
                previous,
                today_date="2026-12-30",
                reason="test",
            )

            system = svc._call_life_plan_json.await_args.args[1]
            self.assertIn("NSFW MODE", system)
            self.assertIn("NTR=100.0%", system)
            self.assertIn("every today_event", system)
            self.assertIn("Create fresh combinations every day", system)

        asyncio.run(run())

        svc = self.make_service()
        materials = {
            "life_profile": {"day_anchor": "home"},
            "character_card": {"nsfw_mode": True, "purity": -1},
        }
        first = svc._heuristic_life_plan(
            "telegram:nsfw-life-fallback",
            today_date="2026-12-30",
            materials=materials,
        )
        second = svc._heuristic_life_plan(
            "telegram:nsfw-life-fallback",
            today_date="2026-12-31",
            materials=materials,
        )
        first_events = first["today"]["events"]
        second_events = second["today"]["events"]
        self.assertTrue(first_events)
        self.assertTrue(all("第三者" in event["text"] for event in first_events))
        self.assertNotEqual(
            [event["text"] for event in first_events],
            [event["text"] for event in second_events],
        )

    def test_public_exposure_guard_is_disabled_only_in_nsfw_mode(self):
        svc = self.make_service()
        sid = "telegram:nsfw-native"
        state = self._enable(svc, sid, 10)
        session_schema.set_outfit(state, "black lingerie")
        session_schema.set_wardrobe(state, {"lingerie": "black lingerie"})

        positive, negative = svc._build_prompt(
            "completely nude in a public park, visible nipples and pussy",
            session_id=sid,
            clothing_off="completely nude",
        )

        self.assertIn("visible nipples and pussy", positive)
        self.assertNotIn("nude, topless, bottomless", negative)

        session_schema.set_character_value(state, "nsfw_mode", False)
        _positive, normal_negative = svc._build_prompt(
            "walking through a public park in black lingerie",
            session_id=sid,
        )
        self.assertIn("nude, topless, bottomless", normal_negative)


if __name__ == "__main__":
    unittest.main()
