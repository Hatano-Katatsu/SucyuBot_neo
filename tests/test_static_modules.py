from __future__ import annotations

import unittest
from html.parser import HTMLParser
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
STATIC_ROOT = PROJECT_ROOT / "telegram_comfyui_selfie" / "static"


class StaticModuleBoundaryTestCase(unittest.TestCase):
    """保留页面加载与用户功能契约，不固定函数必须位于哪个文件。"""

    def test_frontend_dependencies_load_once_before_entrypoint(self):
        class Scripts(HTMLParser):
            def __init__(self):
                super().__init__()
                self.sources = []

            def handle_starttag(self, tag, attrs):
                if tag == "script":
                    self.sources.append(dict(attrs).get("src"))

        parser = Scripts()
        parser.feed((STATIC_ROOT / "index.html").read_text(encoding="utf-8"))
        sources = parser.sources
        self.assertEqual(sources.count("/static/app.js"), 1)
        for name in ("frontend_core", "admin_logs", "world_ui", "character_ui"):
            with self.subTest(module=name):
                src = f"/static/{name}.js"
                self.assertEqual(sources.count(src), 1)
                self.assertLess(sources.index(src), sources.index("/static/app.js"))
                self.assertTrue((STATIC_ROOT / f"{name}.js").is_file())
