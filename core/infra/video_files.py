"""视频文件：下载、压缩、切片、截帧、清理。只管文件和外部命令，不懂业务，不调模型。

``host`` 提供 ``config``、``settings`` 和 ``_run_process``。它就是插件对象本身。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
import uuid
import weakref
from urllib.parse import urlsplit, urlunsplit

from astrbot.api import logger

from ..config import TEMP_VIDEO_DIR
from ..network import download_proxy_args, redact_proxy_error
from ..video_diagnostics import exception_detail, safe_detail, set_call_diagnostic
from .cache_files import KEPT_VIDEO_DIR, KEPT_VIDEO_PREFIX, drop_old_kept_videos


def _yt_dlp_error(stderr):
    """从 yt-dlp 的输出里挑真正的错误。

    开头常是「版本超过 90 天」之类的 WARNING，只截前面就看不到错误；错误后面还跟着一句
    固定的「Confirm you are on the latest version」，不代表真是版本问题，也去掉。
    """
    errors = [line.strip() for line in str(stderr).splitlines() if line.startswith("ERROR:")]
    text = errors[-1] if errors else str(stderr).strip()
    return re.split(r"[;,.]? *please report this issue", text, flags=re.IGNORECASE)[0]


# 连不上、断开、解析不了域名这类错误跟格式无关：换个格式还是同一个网页、同一条线路，
# 逐档重试只是多等几轮。碰到就不再换格式，直接去探线路换镜像。
_NETWORK_ERROR_HINTS = (
    "unable to download webpage", "unable to download video data", "unable to download json",
    "name resolution", "name or service not known", "failed to resolve", "getaddrinfo",
    "connection reset", "connection refused", "connection aborted", "network is unreachable",
    "timed out", "remote end closed", "incompleteread", "ssl:", "eof occurred",
)


def _is_network_error(message):
    text = str(message or "").lower()
    return any(hint in text for hint in _NETWORK_ERROR_HINTS)


# 有的机器连不上 B 站分到的视频线路。各线路的路径和签名通用，换个域名就能下到同一份文件，
# 所以直连全失败时探一下线路，不通就换下面这几个镜像。
_CDN_SUFFIX = ".bilivideo.com"
_CDN_MIRROR_HOSTS = (
    "upos-sz-mirrorcos.bilivideo.com",
    "upos-sz-estgcos.bilivideo.com",
    "upos-sz-estgoss.bilivideo.com",
)
_CDN_PROBE_TIMEOUT = 3
# 换镜像下成功以后，这么久之内的下载直接先走镜像，不再先在不通的线路上等。
_CDN_MIRROR_STICKY_SECONDS = 3600


def _cdn_host(url):
    """B 站视频线路的域名；不是视频线路就返回空串。"""
    try:
        host = urlsplit(str(url)).hostname or ""
    except ValueError:
        return ""
    return host if host.endswith(_CDN_SUFFIX) else ""


def _swap_host(url, host):
    parts = urlsplit(str(url))
    netloc = host if parts.port is None else f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def _drop_cookies(value):
    """视频信息里 yt-dlp 会带上 cookie（``cookies`` 字段和请求头里的 Cookie），写文件前去掉。"""
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            if key == "cookies":
                continue
            if key == "http_headers" and isinstance(item, dict):
                cleaned[key] = {k: v for k, v in item.items() if str(k).lower() != "cookie"}
                continue
            cleaned[key] = _drop_cookies(item)
        return cleaned
    if isinstance(value, list):
        return [_drop_cookies(item) for item in value]
    return value


async def _reachable_host(hosts):
    """同时连各域名的 443，按给的顺序返回第一个连得上的。"""
    async def probe(host):
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, 443), timeout=_CDN_PROBE_TIMEOUT)
            writer.close()
            return True
        except Exception:
            return False

    results = await asyncio.gather(*(probe(host) for host in hosts))
    return next((host for host, ok in zip(hosts, results) if ok), "")


class VideoFiles:
    def __init__(self, host):
        self._host = host
        self._mirror_until = 0.0
        self._download_locks = weakref.WeakValueDictionary()

    @property
    def config(self):
        return self._host.config

    @property
    def settings(self):
        return self._host.settings

    async def _run_process(self, *args, **kwargs):
        return await self._host.processes._run_process(*args, **kwargs)

    # 分辨率回退链：先尝试无需合并的 MP4，避免无 ffmpeg 时只留下 m4a；再尝试高质量音视频合并。
    def _format_fallbacks(self, max_height=480):
        try:
            cap = max(144, int(max_height or 480))
        except Exception:
            cap = 480
        heights = [h for h in (360, 480, 720) if h <= cap]
        if not heights:
            heights = [cap]
        elif heights[-1] != cap and cap not in (360, 480, 720):
            heights.append(cap)

        formats = []
        for h in heights:
            formats.extend([
                # 横屏视频的短边通常是 height，竖屏视频的短边则是 width。
                # 两种方向都纳入同一档回退，避免 360x640 这类竖屏视频
                # 因 height>360 被误判为“没有 360p 格式”。
                f"best[ext=mp4][vcodec!=none][acodec!=none][height<={h}]/"
                f"best[ext=mp4][vcodec!=none][acodec!=none][width<={h}]/"
                f"best[height<={h}][vcodec!=none][acodec!=none]/"
                f"best[width<={h}][vcodec!=none][acodec!=none]",
                f"bestvideo[ext=mp4][height<={h}]+bestaudio[ext=m4a]/"
                f"bestvideo[ext=mp4][width<={h}]+bestaudio[ext=m4a]/"
                f"bestvideo[height<={h}]+bestaudio/"
                f"bestvideo[width<={h}]+bestaudio/"
                f"best[height<={h}]/best[width<={h}]",
            ])
        formats.extend([
            "bestvideo+bestaudio/best",
            "worst[ext=mp4][vcodec!=none]/worst[vcodec!=none]",
        ])
        return formats

    def _download_plan(self, max_height, prefer_high):
        """依次试的格式，和每次都带上的排序参数。

        平时看片用不着清楚，从最低一档往上试。``prefer_high``（发到 QQ 用）先试不超过 ``max_height`` 的最高一档，
        不成再照平时的顺序兜底。``res`` 按短边算，竖屏的 720x1280 也算 720p。
        """
        formats = self._format_fallbacks(max_height)
        if not prefer_high:
            return formats, []
        best = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"
        return [best, *formats], ["--format-sort", f"res:{max_height}"]

    _VIDEO_FILE_EXTS = {".mp4", ".mkv", ".webm", ".mov"}
    _AUDIO_FILE_EXTS = {".m4a", ".mp3", ".aac", ".opus", ".flac", ".wav"}
    _VIDEO_DOWNLOAD_FORMAT_TIMEOUT = 120
    _VIDEO_DOWNLOAD_MAX_TIMEOUT = 3600
    _VIDEO_DOWNLOAD_MAX_TIMEOUTS = 2

    def _video_download_timeout(self, duration):
        """单个格式的下载等待秒数：至少 120 秒，长视频按时长的一半放宽。"""
        try:
            seconds = float(duration or 0)
        except (TypeError, ValueError):
            seconds = 0
        return int(min(self._VIDEO_DOWNLOAD_MAX_TIMEOUT, max(self._VIDEO_DOWNLOAD_FORMAT_TIMEOUT, seconds / 2)))

    def _pick_downloaded_video_file(self, bvid, output_dir=None):
        output_dir = output_dir or TEMP_VIDEO_DIR
        if not os.path.isdir(output_dir):
            return None
        candidates = []
        for name in os.listdir(output_dir):
            if not name.startswith(bvid) or name.endswith("_cookies.txt"):
                continue
            fp = os.path.join(output_dir, name)
            if not os.path.isfile(fp) or name.endswith((".part", ".ytdl")):
                continue
            ext = os.path.splitext(name)[1].lower()
            if ext in self._AUDIO_FILE_EXTS:
                continue
            if ext not in self._VIDEO_FILE_EXTS:
                continue
            size = os.path.getsize(fp)
            if size > 0:
                candidates.append((ext == ".mp4", size, fp))
        if not candidates:
            return None
        candidates.sort(reverse=True)
        return candidates[0][2]

    async def _download_video(self, bvid, max_height=480, *, output_dir=None, duration=None, prefer_high=False):
        """拿一份视频文件，放在 ``output_dir``（默认临时目录）。这份归调用方，用完自己删。

        一天内下过的直接用留着的那份；同一个视频同时只下一次，后来的等它下完。
        ``prefer_high``：要不超过 ``max_height`` 的最高一档，按清晰度单独留一份；平时看片哪份都能用。
        """
        set_call_diagnostic()
        prefer_high = prefer_high and max_height > 360  # 360p 本来就是平时下的那一档，共用一份
        quality = f"_{max_height}p" if prefer_high else ""
        lock = self._download_locks.get(bvid)
        if lock is None:
            lock = self._download_locks[bvid] = asyncio.Lock()
        async with lock:
            keep_dir = os.path.join(TEMP_VIDEO_DIR, KEPT_VIDEO_DIR)
            drop_old_kept_videos(TEMP_VIDEO_DIR)
            kept = self._kept_video(bvid, quality)
            if kept:
                logger.info(f"[BiliBot] 这个视频刚下载过({bvid})，直接用留着的文件")
            try:
                if not kept:
                    os.makedirs(keep_dir, exist_ok=True)
                    try:
                        fetched = await self._fetch_video(
                            bvid, max_height, output_dir=keep_dir, duration=duration, prefer_high=prefer_high)
                        if not fetched:
                            return None
                        ext = os.path.splitext(fetched)[1].lower()
                        kept = os.path.join(keep_dir, f"{KEPT_VIDEO_PREFIX}{bvid}{quality}{ext}")
                        os.replace(fetched, kept)
                        # yt-dlp 会把修改时间写成视频发布的时间，改成现在，过期才算得对
                        os.utime(kept)
                    finally:
                        self._cleanup_partial_downloads(bvid, output_dir=keep_dir)
                target = os.path.join(
                    output_dir or TEMP_VIDEO_DIR, f"{bvid}_{uuid.uuid4().hex[:8]}{os.path.splitext(kept)[1]}")
                try:
                    os.link(kept, target)
                except OSError:  # 有的文件系统不支持硬链接
                    await asyncio.to_thread(shutil.copyfile, kept, target)
            except OSError as exc:
                set_call_diagnostic(reason=exception_detail(exc, self.config))
                logger.warning(f"[BiliBot] 视频文件存取失败({bvid}): {exception_detail(exc, self.config)}")
                return None
            # 领走之后再清：太大的视频留不下，但这一次照样能用
            drop_old_kept_videos(TEMP_VIDEO_DIR)
            return target

    def _kept_video(self, bvid, quality=""):
        """留着的那份。要清楚的（``quality`` 如 ``_720p``）只认同一档；平时的先用最小那份，没有就用清楚的。"""
        keep_dir = os.path.join(TEMP_VIDEO_DIR, KEPT_VIDEO_DIR)
        stem = f"{KEPT_VIDEO_PREFIX}{bvid}"
        try:
            names = sorted(os.listdir(keep_dir), key=len)
        except OSError:
            return None
        for name in names:
            base, ext = os.path.splitext(name)
            if ext in self._VIDEO_FILE_EXTS and (base == stem + quality or not quality and base.startswith(f"{stem}_")):
                return os.path.join(keep_dir, name)
        return None

    async def _fetch_video(self, bvid, max_height=480, *, output_dir=None, duration=None, prefer_high=False):
        """真去下载。文件都用 bvid 开头、下之前会清掉同名残留，所以只给 ``_download_video`` 在锁里用。"""
        set_call_diagnostic()
        timeout = self._video_download_timeout(duration)
        download_dir = output_dir or TEMP_VIDEO_DIR
        proxy_args = download_proxy_args(self.config)
        output_template = os.path.join(download_dir, f"{bvid}.%(ext)s")
        # 生成 Netscape 格式 cookie 文件，兼容新版 yt-dlp
        cookie_file = os.path.join(download_dir, f"{bvid}_cookies.txt")
        sessdata = self.settings.get("SESSDATA")
        bili_jct = self.settings.get("BILI_JCT")
        dede_uid = self.settings.get("DEDE_USER_ID")
        buvid3 = self.settings.get("BUVID3")
        cookie_content = (
            "# Netscape HTTP Cookie File\n"
            f".bilibili.com\tTRUE\t/\tFALSE\t0\tSESSDATA\t{sessdata}\n"
            f".bilibili.com\tTRUE\t/\tFALSE\t0\tbili_jct\t{bili_jct}\n"
            f".bilibili.com\tTRUE\t/\tFALSE\t0\tDedeUserID\t{dede_uid}\n"
        )
        if buvid3:
            cookie_content += f".bilibili.com\tTRUE\t/\tFALSE\t0\tbuvid3\t{buvid3}\n"
        try:
            fd = os.open(cookie_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(cookie_content)
        except Exception as e:
            set_call_diagnostic(reason=exception_detail(e, self.config))
            logger.warning(f"[BiliBot] Cookie文件写入失败: {exception_detail(e, self.config)}")
            return None

        last_err = ""
        # 配了代理时下载走代理，从本机直连探线路说明不了什么，就不换镜像。
        try_mirror = not proxy_args
        try:
            if try_mirror and time.monotonic() < getattr(self, "_mirror_until", 0.0):
                try_mirror = False  # 先走过镜像了，直连也失败的话不再探第二次
                fp = await self._download_from_mirror(bvid, max_height, cookie_file, output_dir, duration, prefer_high)
                if fp:
                    return fp
            formats, sort_args = self._download_plan(max_height, prefer_high)
            total_formats = len(formats)
            timeout_count = 0
            idx = 0
            while idx < total_formats:
                format_index = idx + 1
                fmt = formats[idx]
                # 清理上一轮可能残留的部分文件
                self._cleanup_partial_downloads(bvid, output_dir=output_dir) if output_dir else self._cleanup_partial_downloads(bvid)
                logger.info(
                    f"[BiliBot] 开始下载({bvid})，格式 {format_index}/{total_formats}，"
                    f"单次最多等待 {timeout} 秒"
                )
                code, _, stderr = await self._run_process(
                    "yt-dlp", "-o", output_template,
                    "--format", fmt, *sort_args,
                    "--no-playlist", "--merge-output-format", "mp4", "--remux-video", "mp4",
                    "--cookies", cookie_file,
                    "--add-header", "Referer: https://www.bilibili.com",
                    "--limit-rate", "2M",
                    *proxy_args,
                    f"https://www.bilibili.com/video/{bvid}",
                    timeout=timeout,
                )
                if code == 0:
                    fp = self._pick_downloaded_video_file(bvid, output_dir=output_dir) if output_dir else self._pick_downloaded_video_file(bvid)
                    if fp:
                        logger.info(f"[BiliBot] 视频下载成功({bvid})，格式: {fmt}，文件: {os.path.basename(fp)}")
                        return fp
                    last_err = "yt-dlp 成功退出，但没有产出可发送的视频文件（可能只下载到音频）"
                    next_step = "尝试下一个格式" if format_index < total_formats else "已无后续格式"
                    logger.info(f"[BiliBot] {last_err}({bvid})，{next_step}")
                    idx += 1
                    continue
                if code == 124:
                    last_err = f"下载超时（等了 {timeout} 秒）"
                    if prefer_high and idx == 0:
                        logger.info(f"[BiliBot] {last_err}({bvid})，清楚的下不动，改下小的")
                        idx += 1
                        continue
                    timeout_count += 1
                    if timeout > self._VIDEO_DOWNLOAD_FORMAT_TIMEOUT:
                        # 长视频已经等够久了，换格式只会从头再下一遍。
                        logger.info(f"[BiliBot] {last_err}({bvid})，不再尝试其他格式")
                        break
                    if timeout_count >= self._VIDEO_DOWNLOAD_MAX_TIMEOUTS:
                        if idx < total_formats - 1:
                            logger.info(
                                f"[BiliBot] {last_err}({bvid})，累计超时 {timeout_count} 次，"
                                "跳过其余高码率格式，直接尝试最低画质兜底"
                            )
                            idx = total_formats - 1
                            continue
                        logger.info(f"[BiliBot] {last_err}({bvid})，兜底格式也已超时，停止重试")
                        break
                    idx += 1
                    continue
                last_err = _yt_dlp_error(redact_proxy_error(stderr, self.config))[:200] if stderr else "unknown error"
                if _is_network_error(last_err):
                    logger.info(
                        f"[BiliBot] 格式 {format_index}/{total_formats} 下载失败({bvid})，是网络问题，"
                        f"不再换格式: {last_err[:80]}"
                    )
                    break
                next_step = "尝试下一个格式" if format_index < total_formats else "已无后续格式"
                logger.info(
                    f"[BiliBot] 格式 {format_index}/{total_formats} 下载失败({bvid})，"
                    f"{next_step}: {last_err[:80]}"
                )
                idx += 1
            if try_mirror:
                fp = await self._download_from_mirror(bvid, max_height, cookie_file, output_dir, duration, prefer_high)
                if fp:
                    return fp
        finally:
            try:
                os.remove(cookie_file)
            except OSError:
                pass

        set_call_diagnostic(reason=safe_detail(last_err, self.config))
        logger.warning(f"[BiliBot] 视频下载全部失败({bvid}): {safe_detail(last_err, self.config)}")
        return None

    async def _download_from_mirror(self, bvid, max_height, cookie_file, output_dir, duration, prefer_high=False):
        """探线路、必要时换镜像下载。下到了就记住一小时内先走镜像；没下到就清掉这个记号。"""
        try:
            fp = await self._download_via_mirror(
                bvid, max_height, cookie_file, output_dir=output_dir, duration=duration, prefer_high=prefer_high)
        except Exception as exc:
            logger.info(f"[BiliBot] 换镜像下载出错({bvid}): {exception_detail(exc, self.config)[:120]}")
            fp = None
        self._mirror_until = time.monotonic() + _CDN_MIRROR_STICKY_SECONDS if fp else 0.0
        return fp

    async def _download_via_mirror(self, bvid, max_height, cookie_file, *, output_dir=None, duration=None,
                                   prefer_high=False):
        """原线路有一个连得上就返回 None（不是线路的问题）；都连不上才换成能连上的镜像域名下载。"""
        download_dir = output_dir or TEMP_VIDEO_DIR
        # 不用 bvid 开头：_cleanup_partial_downloads 会删掉 bvid 开头的文件
        info_file = os.path.join(download_dir, f"_cdn_{bvid}.json")
        try:
            code, stdout, _ = await self._run_process(
                "yt-dlp", "-J", "--no-playlist",
                "--cookies", cookie_file,
                "--add-header", "Referer: https://www.bilibili.com",
                f"https://www.bilibili.com/video/{bvid}",
                timeout=60,
            )
            if code != 0 or not str(stdout).strip():
                return None
            try:
                info = json.loads(stdout)
            except ValueError:
                return None
            if not isinstance(info, dict):
                return None
            entries = [item for item in (info.get("formats") or []) if isinstance(item, dict)]
            hosts = list(dict.fromkeys(host for item in entries if (host := _cdn_host(item.get("url")))))
            if not hosts or await _reachable_host(hosts):
                return None
            mirror = await _reachable_host([host for host in _CDN_MIRROR_HOSTS if host not in hosts])
            if not mirror:
                logger.info(f"[BiliBot] 视频线路和镜像都连不上({bvid})")
                return None
            for item in entries:
                for key in ("url", "manifest_url"):
                    if _cdn_host(item.get(key)):
                        item[key] = _swap_host(item[key], mirror)
                for fragment in item.get("fragments") or []:
                    if isinstance(fragment, dict) and _cdn_host(fragment.get("url")):
                        fragment["url"] = _swap_host(fragment["url"], mirror)
            fd = os.open(info_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(_drop_cookies(info), handle, ensure_ascii=False)
            logger.info(f"[BiliBot] 视频线路连不上({bvid})，改走 {mirror}")
            output_template = os.path.join(download_dir, f"{bvid}.%(ext)s")
            timeout = self._video_download_timeout(duration)
            formats, sort_args = self._download_plan(max_height, prefer_high)
            total_formats = len(formats)
            timeout_count = 0
            idx = 0
            while idx < total_formats:
                fmt = formats[idx]
                self._cleanup_partial_downloads(bvid, output_dir=output_dir)
                code, _, stderr = await self._run_process(
                    "yt-dlp", "--load-info-json", info_file,
                    "-o", output_template,
                    "--format", fmt, *sort_args,
                    "--no-playlist", "--merge-output-format", "mp4", "--remux-video", "mp4",
                    "--limit-rate", "2M",
                    timeout=timeout,
                )
                if code == 0:
                    fp = self._pick_downloaded_video_file(bvid, output_dir=output_dir)
                    if fp:
                        logger.info(f"[BiliBot] 视频下载成功({bvid})，线路 {mirror}，格式: {fmt}")
                        return fp
                elif code == 124 and prefer_high and idx == 0:
                    pass  # 清楚的下不动，改下小的
                elif code == 124:
                    timeout_count += 1
                    if timeout > self._VIDEO_DOWNLOAD_FORMAT_TIMEOUT:
                        break
                    if timeout_count >= self._VIDEO_DOWNLOAD_MAX_TIMEOUTS:
                        if idx < total_formats - 1:
                            idx = total_formats - 1
                            continue
                        break
                elif stderr and _is_network_error(_yt_dlp_error(stderr)):
                    logger.info(f"[BiliBot] 镜像 {mirror} 也连不上({bvid})，不再换格式")
                    break
                idx += 1
            return None
        finally:
            try:
                os.remove(info_file)
            except OSError:
                pass

    def _cleanup_partial_downloads(self, bvid, output_dir=None):
        """清理某个 bvid 的残留下载文件（不删 cookie）"""
        output_dir = output_dir or TEMP_VIDEO_DIR
        if not os.path.isdir(output_dir):
            return
        for name in os.listdir(output_dir):
            if name.startswith(bvid) and not name.endswith("_cookies.txt"):
                try:
                    fp = os.path.join(output_dir, name)
                    if os.path.isfile(fp):
                        os.remove(fp)
                except OSError:
                    pass

    async def _get_video_duration(self, video_path):
        """获取视频实际时长（秒）"""
        code, stdout, _ = await self._run_process(
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            video_path, timeout=60,
        )
        try:
            return float(stdout.strip()) if code == 0 and stdout.strip() else 0.0
        except ValueError:
            return 0.0

    def _audio_args(self):
        """给视频模型的片段带不带声音。带的话转单声道低码率，体积只多一点；没有音轨也不报错（``0:a?``）。"""
        if not self.settings.get("VIDEO_VISION_AUDIO"):
            return ["-an"]
        return ["-map", "0:v:0", "-map", "0:a?", "-c:a", "aac", "-ac", "1", "-b:a", "32k"]

    async def _compress_video(self, input_path, timeout=300):
        """压缩单段视频，AI分析用，极速编码优先。"""
        output_path = input_path.rsplit(".", 1)[0] + "_compressed.mp4"
        code, _, stderr = await self._run_process(
            "ffmpeg", "-y", "-i", input_path,
            "-vf", "scale=360:-2", *self._audio_args(),
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "35",
            output_path, timeout=timeout,
        )
        if code != 0 or not os.path.exists(output_path) or os.path.getsize(output_path) == 0:
            logger.warning(f"[BiliBot] 视频压缩失败或输出为空，回退原视频: {stderr[:160] if stderr else ''}")
            return input_path
        try:
            os.remove(input_path)
        except OSError:
            pass
        return output_path

    async def _slice_video_segments(self, video_path, segment_sec=300, max_segments=10):
        """将长视频切成多个片段，每段 segment_sec 秒，最多 max_segments 段，返回片段路径列表。
        短视频（<=segment_sec）直接压缩返回单段。"""
        duration = await self._get_video_duration(video_path)
        if duration <= 0:
            duration = segment_sec  # 拿不到时长就当一段处理

        if duration <= segment_sec:
            # 短视频：直接压缩整段
            compressed = await self._compress_video(video_path, timeout=max(300, int(duration)))
            return [compressed]

        # 长视频：切片
        segments = []
        num_segments = min(int(duration // segment_sec) + (1 if duration % segment_sec > 10 else 0), max_segments)
        base = video_path.rsplit(".", 1)[0]
        for i in range(num_segments):
            start = i * segment_sec
            seg_path = f"{base}_seg{i}.mp4"
            code, _, stderr = await self._run_process(
                "ffmpeg", "-y", "-ss", str(start), "-i", video_path,
                "-t", str(segment_sec),
                "-vf", "scale=360:-2", *self._audio_args(),
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "35",
                seg_path, timeout=max(300, int(segment_sec)),
            )
            if code == 0 and os.path.exists(seg_path):
                segments.append(seg_path)
            else:
                logger.warning(f"[BiliBot] 切片{i}失败: {stderr[:100] if stderr else 'unknown'}")
        # 清理原始文件
        try:
            os.remove(video_path)
        except OSError:
            pass
        if not segments:
            logger.warning("[BiliBot] 所有切片均失败")
        return segments

    async def _extract_video_frames(self, video_path, count=5):
        frame_dir = video_path.rsplit(".", 1)[0] + "_frames"
        os.makedirs(frame_dir, exist_ok=True)
        code, stdout, _ = await self._run_process(
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            video_path, timeout=60,
        )
        try:
            duration = float(stdout.strip()) if code == 0 and stdout.strip() else 30.0
        except ValueError:
            duration = 30.0
        frames = []
        for i in range(count):
            ts = duration * (i + 1) / (count + 1)
            frame_path = os.path.join(frame_dir, f"frame_{i}.jpg")
            code, _, _ = await self._run_process(
                "ffmpeg", "-y", "-ss", f"{ts:.2f}", "-i", video_path,
                "-vframes", "1", "-vf", "scale=360:-2", "-q:v", "8",
                frame_path, timeout=120,
            )
            if code == 0 and os.path.exists(frame_path):
                frames.append(frame_path)
        return frames

    def _cleanup_video_artifacts(self, video_path, frames=None):
        paths = list(frames or [])
        if video_path:
            paths.append(video_path)
            frame_dir = video_path.rsplit(".", 1)[0] + "_frames"
        else:
            frame_dir = ""
        for path in paths:
            try:
                if path and os.path.isfile(path):
                    os.remove(path)
            except OSError:
                pass
        if frame_dir and os.path.isdir(frame_dir):
            try:
                shutil.rmtree(frame_dir)
            except OSError:
                pass
