from __future__ import annotations

import asyncio
import json
import time
import unittest

from tests.support import ServiceFixtureMixin


class ActivityLogPolicyTestCase(ServiceFixtureMixin, unittest.TestCase):
    """活动日志只留交互/决策/高价值 debug，完整 payload 走按保留期清理的 payload 日志。"""

    def test_activity_log_truncates_oversized_body(self):
        async def run():
            svc = self.make_service()
            svc.config["user_log_body_chars"] = "200"
            svc._ulog("telegram:1", "PUSH", "x" * 500)
            text = svc._user_log_path("telegram:1").read_text(encoding="utf-8")
            line = text.strip().splitlines()[-1]
            self.assertIn("PUSH", line)
            self.assertIn("已截断 300 字", line)
            self.assertLess(len(line), 400)
        asyncio.run(run())

    def test_activity_log_keeps_full_body_when_limit_disabled(self):
        async def run():
            svc = self.make_service()
            svc.config["user_log_body_chars"] = "0"
            svc._ulog("telegram:1", "PUSH", "y" * 5000)
            text = svc._user_log_path("telegram:1").read_text(encoding="utf-8")
            self.assertIn("y" * 5000, text)
        asyncio.run(run())

    def test_payload_log_keeps_full_body_and_stays_out_of_activity_log(self):
        async def run():
            svc = self.make_service()
            body = "z" * 5000
            svc._ulog_payload("telegram:1", "ANIMAFLOW_PAYLOAD", body)
            self.assertFalse(svc._user_log_path("telegram:1").exists())
            rows = [
                json.loads(line)
                for line in svc._payload_log_path().read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(rows[-1]["tag"], "ANIMAFLOW_PAYLOAD")
            self.assertEqual(rows[-1]["body"], body)
            self.assertEqual(rows[-1]["session_id"], "telegram:1")
        asyncio.run(run())

    def test_payload_log_prunes_entries_older_than_retention(self):
        async def run():
            svc = self.make_service()
            svc.config["debug_log_retention_days"] = "30"
            path = svc._payload_log_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            stale = {"ts": time.time() - 40 * 86400, "time": "2000-01-01 00:00:00", "session_id": "telegram:1", "tag": "PROMPT", "body": "stale"}
            fresh = {"ts": time.time(), "time": "2026-01-01 00:00:00", "session_id": "telegram:1", "tag": "PROMPT", "body": "fresh"}
            path.write_text(
                json.dumps(stale, ensure_ascii=False) + "\n" + json.dumps(fresh, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            svc._ulog_payload("telegram:1", "PROMPT", "new")
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("stale", text)
            self.assertIn("fresh", text)
            self.assertIn("new", text)
        asyncio.run(run())

    def test_expired_log_archives_are_pruned_by_age(self):
        async def run():
            svc = self.make_service()
            base = svc._user_log_dir() / "payload_debug.jsonl"
            base.parent.mkdir(parents=True, exist_ok=True)
            base.write_text("", encoding="utf-8")
            archive_dir = base.parent / "chunks"
            archive_dir.mkdir(parents=True, exist_ok=True)
            old_archive = archive_dir / "payload_debug.20250101_000000.jsonl"
            new_archive = archive_dir / "payload_debug.20260928_000000.jsonl"
            old_archive.write_text("{}\n", encoding="utf-8")
            new_archive.write_text("{}\n", encoding="utf-8")
            old_stamp = time.time() - 40 * 86400
            import os
            os.utime(old_archive, (old_stamp, old_stamp))
            svc._prune_log_by_age(base, svc._debug_log_retention_days())
            self.assertFalse(old_archive.exists())
            self.assertTrue(new_archive.exists())
        asyncio.run(run())

    def test_default_config_keeps_log_limits_registered(self):
        from telegram_comfyui_selfie.defaults import DEFAULT_CONFIG

        self.assertEqual(str(DEFAULT_CONFIG["user_log_body_chars"]), "2000")
        self.assertEqual(str(DEFAULT_CONFIG["debug_log_retention_days"]), "30")
