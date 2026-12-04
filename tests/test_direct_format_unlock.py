"""#107：auto 锁定的直读报文回了格式不对的记录，要解锁，下次换下一种报文。"""
import unittest

from test_autonomous_ranges import _install_astrbot_stub

_install_astrbot_stub()

from core.domain.video_watch import VideoWatch, _AUTO_PROBE_ORDER


class _Probe:
    _video_direct_key = staticmethod(lambda provider_id, model, fmt: (provider_id, model))
    _video_format_probe_cache = VideoWatch._video_format_probe_cache
    _video_bad_output_map = VideoWatch._video_bad_output_map
    _drop_bad_direct_format = VideoWatch._drop_bad_direct_format


class DirectFormatUnlockTests(unittest.TestCase):
    def test_auto_lock_is_dropped_and_remembered(self):
        probe = _Probe()
        probe._video_format_probe_cache()[("vp", "vm")] = "openai"
        self.assertTrue(probe._drop_bad_direct_format("vp", "vm", "auto"))
        self.assertNotIn(("vp", "vm"), probe._video_format_probe_cache())
        self.assertEqual(probe._video_bad_output_map()[("vp", "vm")], {"openai"})
        remaining = [item for item in _AUTO_PROBE_ORDER if item not in probe._video_bad_output_map()[("vp", "vm")]]
        self.assertEqual(remaining[0], "file")

    def test_explicit_format_is_left_alone(self):
        probe = _Probe()
        probe._video_format_probe_cache()[("vp", "vm")] = "qwen"
        self.assertFalse(probe._drop_bad_direct_format("vp", "vm", "qwen"))
        self.assertEqual(probe._video_format_probe_cache()[("vp", "vm")], "qwen")

    def test_nothing_locked_returns_false(self):
        self.assertFalse(_Probe()._drop_bad_direct_format("vp", "vm", "auto"))


class TooLongToWatchTests(unittest.TestCase):
    def test_skip_rule(self):
        import types
        from core.features._watch_video import WatchVideo
        from core.settings import Settings
        check = lambda limit, video, duration: WatchVideo._too_long_to_watch(
            types.SimpleNamespace(settings=Settings({"PROACTIVE_VIDEO_MAX_MINUTES": limit})), video, {"duration": duration})
        self.assertEqual(check(0, {}, 3600), "")
        self.assertEqual(check(20, {}, 20 * 60), "")
        self.assertIn("30 分钟", check(20, {}, 30 * 60))
        self.assertEqual(check(20, {"_source": "memo"}, 30 * 60), "")
