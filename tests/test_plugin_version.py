"""What the plugin market reads: the version (same as in the code) and the logo files."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PluginVersionTests(unittest.TestCase):
    def test_metadata_and_code_versions_match(self):
        metadata = (ROOT / "metadata.yaml").read_text(encoding="utf-8")
        config = (ROOT / "core" / "config.py").read_text(encoding="utf-8")
        meta_version = re.search(r"^version:\s*(\S+)", metadata, re.M).group(1)
        code_version = re.search(r'^PLUGIN_VERSION = "([^"]+)"', config, re.M).group(1)
        self.assertEqual(meta_version, code_version)

    def test_logos_are_real_square_pngs(self):
        # 插件市场不认改了后缀的 JPEG，图标会空着
        for name in ("logo.png", "pages/bilibot/assets/logo.png"):
            head = (ROOT / name).read_bytes()[:24]
            self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n", name)
            self.assertEqual(head[16:20], head[20:24], name)


if __name__ == "__main__":
    unittest.main()
