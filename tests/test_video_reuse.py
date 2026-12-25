"""下载好的视频留一天：看完再发、边看边发都只下一次。"""
import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core.infra.cache_files import CacheFiles
from video_parts import VideoParts

BV = "BV1TEST12345"


class Probe(VideoParts):
    def __init__(self, *, fail=0, leftover=None):
        self.config = {"SESSDATA": "s", "BILI_JCT": "j", "DEDE_USER_ID": "1"}
        self.fail = fail
        self.leftover = leftover
        self.downloads = 0

    async def _run_process(self, *args, **kwargs):
        if "-J" in args:
            return 1, "", "probe unavailable"
        self.sorts = getattr(self, "sorts", [])
        self.sorts.append(args[args.index("--format-sort") + 1] if "--format-sort" in args else "")
        folder = Path(args[args.index("-o") + 1]).parent
        self.downloads += 1
        await asyncio.sleep(0.01)
        if self.leftover:
            (folder / self.leftover).write_bytes(b"half")
        if self.fail:
            self.fail -= 1
            return 1, "", "ERROR: Unable to download webpage: timed out"
        video = folder / f"{BV}.mp4"
        video.write_bytes(b"video")
        os.utime(video, (1, 1))  # yt-dlp 写的是视频发布时间
        return 0, "", ""


class VideoReuseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.kept = self.root / "kept"
        patcher = patch("core.infra.video_files.TEMP_VIDEO_DIR", folder.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_sending_after_watching_reuses_the_file(self):
        probe = Probe()
        watched = await probe.video_files._download_video(BV)
        os.remove(watched)  # 看完就删自己那份
        sent = await probe.video_files._download_video(BV, max_height=720)
        self.assertEqual(probe.downloads, 1)
        self.assertEqual(Path(sent).read_bytes(), b"video")
        self.assertEqual(Path(sent).parent, self.root)

    async def test_watching_and_sending_together_download_once(self):
        probe = Probe()
        paths = await asyncio.gather(*(probe.video_files._download_video(BV) for _ in range(3)))
        self.assertEqual(probe.downloads, 1)
        self.assertEqual(len(set(paths)), 3)
        os.remove(paths[0])
        self.assertTrue(all(os.path.isfile(path) for path in paths[1:]))

    async def test_sharp_copy_is_kept_apart_and_also_serves_watching(self):
        probe = Probe()
        download = probe.video_files._download_video
        await download(BV)
        await download(BV, 720, prefer_high=True)  # 平时看的那份不够清楚，要重下
        self.assertEqual(probe.sorts, ["", "res:720"])
        await download(BV, 720, prefer_high=True)
        await download(BV)
        self.assertEqual(probe.downloads, 2)
        await download(BV, 1080, prefer_high=True)
        self.assertEqual(probe.downloads, 3)

    async def test_sharp_copy_first_then_watching_downloads_once(self):
        probe = Probe()
        await probe.video_files._download_video(BV, 720, prefer_high=True)
        await probe.video_files._download_video(BV)
        self.assertEqual(probe.downloads, 1)

    async def test_360p_shares_the_everyday_copy(self):
        probe = Probe()
        await probe.video_files._download_video(BV)
        await probe.video_files._download_video(BV, 360, prefer_high=True)
        self.assertEqual(probe.sorts, [""])

    async def test_sharp_download_falls_back_to_the_everyday_formats(self):
        files = Probe().video_files
        formats, sort_args = files._download_plan(720, True)
        self.assertEqual(formats[1:], files._format_fallbacks(720))
        self.assertEqual(sort_args, ["--format-sort", "res:720"])
        self.assertEqual(files._download_plan(720, False), (files._format_fallbacks(720), []))

    async def test_sharp_timeout_on_a_long_video_falls_back_to_small(self):
        class Slow(Probe):
            async def _run_process(self, *args, **kwargs):
                if "-J" not in args and args[args.index("--format") + 1].startswith("bestvideo[ext=mp4]+"):
                    self.slow = getattr(self, "slow", 0) + 1
                    return 124, "", "timeout"
                return await super()._run_process(*args, **kwargs)

        probe = Slow()
        self.assertTrue(await probe.video_files._download_video(BV, 720, prefer_high=True, duration=1800))
        self.assertEqual((probe.slow, probe.downloads), (1, 1))

    async def test_output_dir_gets_its_own_copy(self):
        probe = Probe()
        await probe.video_files._download_video(BV)
        own = self.root / "inspection_x"
        own.mkdir()
        path = await probe.video_files._download_video(BV, output_dir=str(own))
        self.assertEqual(Path(path).parent, own)
        self.assertEqual(probe.downloads, 1)

    async def test_expired_file_is_downloaded_again(self):
        probe = Probe()
        await probe.video_files._download_video(BV)
        old = time.time() - 86500
        os.utime(self.kept / f"done_{BV}.mp4", (old, old))
        await probe.video_files._download_video(BV)
        self.assertEqual(probe.downloads, 2)

    async def test_half_downloaded_file_is_never_reused(self):
        probe = Probe(fail=1, leftover=f"{BV}.f100022.mp4")
        self.assertIsNone(await probe.video_files._download_video(BV))
        self.assertEqual(os.listdir(self.kept), [])
        self.assertTrue(await probe.video_files._download_video(BV))
        self.assertEqual(probe.downloads, 2)
        self.assertEqual(os.listdir(self.kept), [f"done_{BV}.mp4"])

    async def test_oversized_file_is_handed_out_but_not_kept(self):
        probe = Probe()
        with patch("core.infra.cache_files.KEPT_VIDEO_MAX_BYTES", 3):
            path = await probe.video_files._download_video(BV)
        self.assertEqual(Path(path).read_bytes(), b"video")
        self.assertEqual(os.listdir(self.kept), [])

    async def test_copies_when_hard_links_are_not_supported(self):
        probe = Probe()
        with patch("core.infra.video_files.os.link", side_effect=OSError("not supported")):
            path = await probe.video_files._download_video(BV)
        self.assertEqual(Path(path).read_bytes(), b"video")

    async def test_restart_keeps_the_day_and_manual_cleanup_clears_it(self):
        probe = Probe()
        os.remove(await probe.video_files._download_video(BV))
        (self.kept / f"{BV}.f100022.mp4").write_bytes(b"half")
        (self.kept / "done_BV1OLD.mp4").write_bytes(b"old")
        os.utime(self.kept / "done_BV1OLD.mp4", (1, 1))
        (self.root / "BV1OTHER_seg0.mp4").write_bytes(b"temp")
        images = self.root / "no_images"
        with patch("core.infra.cache_files.TEMP_VIDEO_DIR", str(self.root)), \
                patch("core.infra.cache_files.TEMP_IMAGE_DIR", str(images)), \
                patch("core.infra.cache_files.DATA_DIR", str(self.root)), \
                patch("core.infra.cache_files.WEB_SEARCH_CACHE_FILE", str(self.root / "none.json")):
            cache = CacheFiles(probe)
            cache._cleanup_temp_files()  # 插件启停
            self.assertEqual(os.listdir(self.root), ["kept"])
            self.assertEqual(os.listdir(self.kept), [f"done_{BV}.mp4"])
            os.remove(await probe.video_files._download_video(BV))
            self.assertEqual(probe.downloads, 1)
            cache._purge_cache("normal")  # 手动清理
            self.assertEqual(os.listdir(self.root), [])


if __name__ == "__main__":
    unittest.main()
