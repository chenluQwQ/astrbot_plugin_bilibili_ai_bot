import asyncio
import tempfile
import unittest
from unittest.mock import patch

from video_parts import VideoParts


class Probe(VideoParts):
    def __init__(self, results):
        self.config = {"SESSDATA": "s", "BILI_JCT": "j", "DEDE_USER_ID": "1"}
        self.results = list(results)
        self.timeouts = []

    async def _run_process(self, *args, **kwargs):
        # 直连全失败后会用 yt-dlp -J 探一次线路，不算下载，不参与超时断言。
        if "-J" in args:
            return 1, "", "probe unavailable"
        self.timeouts.append(kwargs.get("timeout"))
        return self.results.pop(0) if self.results else (1, "", "failed")


def download(probe, **kwargs):
    with tempfile.TemporaryDirectory() as directory, patch("core.infra.video_files.TEMP_VIDEO_DIR", directory):
        return asyncio.run(probe.video_files._download_video("BV1TEST12345", **kwargs))


class LongVideoDownloadTest(unittest.TestCase):
    def test_timeout_scales_with_duration(self):
        probe = Probe([])
        for duration, expected in ((None, 120), (0, 120), ("bad", 120), (200, 120), (3600, 1800), (86400, 3600)):
            self.assertEqual(probe.video_files._video_download_timeout(duration), expected)

    def test_long_video_timeout_does_not_retry_other_formats(self):
        probe = Probe([(124, "", "timeout")])
        self.assertIsNone(download(probe, duration=3600))
        self.assertEqual(probe.timeouts, [1800])

    def test_short_video_timeout_still_tries_other_formats(self):
        probe = Probe([(124, "", "timeout")])
        self.assertIsNone(download(probe, duration=60))
        self.assertEqual(probe.timeouts, [120] * len(probe.video_files._format_fallbacks(480)))



class NetworkErrorDownloadTest(unittest.TestCase):
    """网络错误跟格式无关，不逐档重试。"""

    def test_network_error_stops_trying_formats(self):
        err = "ERROR: [BiliBili] BV1TEST12345: Unable to download webpage: <urlopen error [Errno -3] Temporary failure in name resolution>"
        probe = Probe([(1, "", err)] * 10)
        self.assertIsNone(download(probe, duration=60))
        self.assertEqual(len(probe.timeouts), 1)

    def test_format_error_still_tries_next_format(self):
        probe = Probe([(1, "", "ERROR: Requested format is not available")] * 10)
        self.assertIsNone(download(probe, duration=60))
        self.assertEqual(len(probe.timeouts), len(probe.video_files._format_fallbacks(480)))

if __name__ == "__main__":
    unittest.main()
