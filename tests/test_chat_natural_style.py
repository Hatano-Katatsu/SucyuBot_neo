from __future__ import annotations

import unittest

from telegram_comfyui_selfie import session_schema
from tests.support import ServiceFixtureMixin


class ChatNaturalStyleRulesTestCase(ServiceFixtureMixin, unittest.TestCase):
    def test_adult_bridge_gated_by_configured_purity(self):
        """越狱段按角色设定的纯良度门控：<=4 注入，>=5 走语言理解规则，两者互斥。"""
        svc = self.make_service()
        sid = "telegram:9530"
        state = svc._get_session_state(sid)
        for purity, expect_bridge in ((4, True), (5, False), (1, True), (10, False)):
            session_schema.set_character_value(state, "purity", purity)
            session_schema.set_character_value(state, "purity_user_set", True)
            joined = "\n".join(m.get("content", "") for m in svc._build_chat_messages(sid, "测试"))
            self.assertEqual("<sys>" in joined, expect_bridge, f"purity={purity}")
            self.assertEqual("<read>" in joined, not expect_bridge, f"purity={purity}")
        # 未显式设置时回落到 default_purity / 兜底值，仍走同一条门控。
        session_schema.set_character_value(state, "purity", None)
        session_schema.set_character_value(state, "purity_user_set", False)
        joined = "\n".join(m.get("content", "") for m in svc._build_chat_messages(sid, "测试"))
        self.assertIn("<sys>", joined)


class RecentReplyClicheReminderTestCase(ServiceFixtureMixin, unittest.TestCase):
    def test_reminder_injected_into_dynamic_tail_when_terms_repeat(self):
        svc = self.make_service()
        sid = "telegram:9527"
        state = svc._get_session_state(sid)
        session_schema.set_chat_history(state, [
            {"role": "user", "content": "在干嘛"},
            {"role": "assistant", "content": "（她顿了顿，把手机扣在桌上。）\n\n「没干嘛。」"},
            {"role": "user", "content": "哦"},
            {"role": "assistant", "content": "（顿了顿。）\n\n「就发呆。」"},
        ])
        note = svc._recent_reply_cliche_reminder(state)
        self.assertIn("顿了顿", note)
        messages = svc._build_chat_messages(sid, "吃饭了吗")
        dynamic = messages[-2]["content"]
        self.assertEqual(messages[-1], {"role": "user", "content": "吃饭了吗"})
        self.assertIn("语气提醒", dynamic)
        # 退避提醒在推进规则之前，推进规则仍然紧贴本轮 user。
        self.assertLess(dynamic.index("语气提醒"), dynamic.index("<focus>"))

    def test_no_reminder_without_repetition(self):
        svc = self.make_service()
        sid = "telegram:9528"
        state = svc._get_session_state(sid)
        session_schema.set_chat_history(state, [
            {"role": "user", "content": "早"},
            {"role": "assistant", "content": "「早啊。」"},
        ])
        self.assertEqual(svc._recent_reply_cliche_reminder(state), "")
        messages = svc._build_chat_messages(sid, "今天干嘛")
        self.assertNotIn("语气提醒", messages[-2]["content"])

    def test_short_context_reset_restarts_counting(self):
        svc = self.make_service()
        sid = "telegram:9529"
        state = svc._get_session_state(sid)
        session_schema.set_chat_history(state, [
            {"role": "assistant", "content": "（顿了顿。）\n\n「嗯。」"},
            {"role": "assistant", "content": "（顿了顿。）\n\n「好。」"},
        ])
        # 切场景后旧回复不计入退避统计。
        session_schema.set_short_context_start(state, 2)
        self.assertEqual(svc._recent_reply_cliche_reminder(state), "")


class PushObjectDedupTestCase(unittest.TestCase):
    """推送侧物件级避重：只拦已经反复出现的物件，单次出现不拦。"""

    def _state(self, now):
        entries = [
            {"ts": now - 3600, "caption": "围裙从包里捞出来，褶子压得跟咸菜似的。",
             "source_kind": "scheduled_push",
             "photo_brief": {"mentioned_objects": ["围裙"], "topic_key": "a1"}},
            {"ts": now - 7200, "caption": "围裙装进包里背了一路，到这会儿还没拆开。",
             "source_kind": "scheduled_push",
             "photo_brief": {"mentioned_objects": ["围裙"], "topic_key": "a2"}},
            {"ts": now - 10800, "caption": "围裙挂上脖子才想起来，今天没打算做饭。",
             "source_kind": "scheduled_push",
             "photo_brief": {"mentioned_objects": ["围裙"], "topic_key": "a3"}},
            {"ts": now - 14400, "caption": "青葡萄洗了一碗，边吃边看窗外。",
             "source_kind": "scheduled_push",
             "photo_brief": {"mentioned_objects": ["青葡萄"], "topic_key": "g1"}},
        ]
        state: dict = {}
        session_schema.set_recent_push_topics(state, entries)
        return state

    def test_repeated_object_is_avoided_single_mention_is_not(self):
        import time

        from telegram_comfyui_selfie.image_planning import (
            _format_forbidden_object_context,
            _recent_repeated_objects_for_push,
        )

        now = time.time()
        state = self._state(now)
        repeated = _recent_repeated_objects_for_push(state, now)
        self.assertIn("围裙", repeated)
        self.assertNotIn("青葡萄", repeated)
        text = _format_forbidden_object_context(repeated)
        self.assertIn("avoid_objects", text)
        self.assertIn("围裙", text)
        # 没有重复物件时不注入任何文本。
        self.assertEqual(_format_forbidden_object_context([]), "")


if __name__ == "__main__":
    unittest.main()
