"""Python unittest wrapper verifying BiliBot Global Search & IME fix."""
from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_JS = ROOT / "pages" / "bilibot" / "app.js"
ENGINE_JS = ROOT / "pages" / "bilibot" / "search-engine.js"
INDEX_JS = ROOT / "pages" / "bilibot" / "search-index.js"
JS_TEST = ROOT / "tests" / "test_global_search.mjs"


class GlobalSearchTests(unittest.TestCase):
    def test_search_modules_exist_and_ime_fix_is_in_place(self):
        self.assertTrue(ENGINE_JS.is_file())
        self.assertTrue(INDEX_JS.is_file())
        app_text = APP_JS.read_text(encoding="utf-8")
        self.assertIn("compositionstart", app_text)
        self.assertIn("compositionend", app_text)
        self.assertIn("#basics-results-region", app_text)
        self.assertIn("#allconfig-results-region", app_text)
        self.assertNotIn("content.innerHTML = renderBasics()", app_text)
        self.assertNotIn("content.innerHTML = renderAllConfig()", app_text)

    def test_node_global_search_suite_passes(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node runtime unavailable")
        for script in (ENGINE_JS, INDEX_JS, APP_JS):
            check = subprocess.run([node, "--check", str(script)], capture_output=True, text=True)
            self.assertEqual(check.returncode, 0, f"Syntax error in {script.name}: {check.stderr}")
        proc = subprocess.run(
            [node, "--test", str(JS_TEST)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(proc.returncode, 0, f"node --test failed:\n{proc.stdout}\n{proc.stderr}")


if __name__ == "__main__":
    unittest.main()
