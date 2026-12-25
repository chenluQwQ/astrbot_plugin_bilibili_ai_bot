"""把总结文字画成图片：找字体、排版、渲染。不管内容也不管发到哪。

画成本子上的一页：日报顶上是当天的日历头，周报顶上是这几天的日期，正文写在横线上。周一到周日各有一个颜色。
"""
from __future__ import annotations

import os
import re
import time
from datetime import datetime, timedelta

from astrbot.api import logger

from ..config import TEMP_IMAGE_DIR
from .host_view import HostView

# 周一到周日：底色、深色
DAY_COLORS = (
    ("#fbdbe5", "#bf4f78"), ("#fde1d0", "#bd653c"), ("#fbedbd", "#92731a"), ("#e0edca", "#5c7b2b"),
    ("#ccebe7", "#2b7976"), ("#d3e3f9", "#3a66ab"), ("#e5dcf7", "#7052b0"),
)
DAY_NAMES = "一二三四五六日"
WEEK_COLORS = ("#f4e6ee", "#bf4f78")
INK, SOFT_INK, RULE, PAPER = "#352d33", "#857a81", "#ebe4e8", "#fffefe"

# 不放在行首的标点（宁可挤出去一格）、不留在行尾的标点
_NO_LINE_START = set("，。、；：？！…—～·）》」』】〕”’,.;:?!)]}%")
_NO_LINE_END = set("（《「『【〔“‘([{")
_WORDS = re.compile(r"[A-Za-z0-9][A-Za-z0-9.'%+-]*|.")
_STAT = re.compile(r"^([^\d·]{1,6})(\d+)([^\d·]{1,3})$")


class SummaryImage(HostView):
    HOST_API = frozenset({"config"})

    _WEEKLY_EMOJI_RE = re.compile(
        "["
        "\U0001F000-\U0001FAFF"   # 各类 emoji / 符号 / 补充区
        "\U00002190-\U000021FF"   # 箭头
        "\U00002460-\U000024FF"   # 带圈数字
        "\U00002600-\U000027BF"   # 杂项符号、装饰符号
        "\U00002B00-\U00002BFF"   # 杂项符号与箭头（⭐ 等）
        "\U0001F1E6-\U0001F1FF"   # 区域指示符
        "\ufe0e\ufe0f\u200d\u20e3"  # 变体选择符 / ZWJ / 组合键帽
        "]+"
    )

    _WEEKLY_KNOWN_TITLES = (
        "本周切片", "意外与反差", "有回声的瞬间", "兴趣坐标", "留给下周",
        "视频", "追番", "直播", "评论区", "动态", "碎碎念", "本周摘要", "总结",
    )

    @staticmethod
    def _weekly_font_has_chinese(path):
        """验证字体是否真的包含中文字形，避免把缺字方框误当作可用字体。"""
        try:
            from PIL import ImageFont
            font = ImageFont.truetype(path, size=28)
            glyphs = []
            for char in "中文周报视频":
                mask = font.getmask(char)
                if not mask.getbbox():
                    return False
                glyphs.append((mask.size, bytes(mask)))
            # 缺字时多个中文字符通常都会映射到同一枚 tofu 方框。
            return len(set(glyphs)) >= 3
        except Exception:
            return False

    def _find_weekly_font(self, bold=False):
        """寻找并验证可渲染中文的字体；没有字体时返回 None。"""
        config = getattr(self, "config", {}) or {}
        configured = str(config.get("SUMMARY_CJK_FONT_PATH", "") or "").strip()
        if configured:
            configured = os.path.abspath(os.path.expanduser(os.path.expandvars(configured)))
        cache_key = (configured, bool(bold))
        cache = getattr(self, "_weekly_font_path_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self._weekly_font_path_cache = cache
        if cache_key in cache:
            return cache[cache_key]

        candidates = []

        def _add(path):
            if path and path not in candidates:
                candidates.append(path)

        _add(configured)
        if bold:
            _add(r"C:\Windows\Fonts\msyhbd.ttc")
            _add("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc")
            _add("/usr/share/fonts/opentype/noto/NotoSansCJKsc-Bold.otf")
            _add("/usr/share/fonts/opentype/source-han-sans/SourceHanSansSC-Bold.otf")
        _add(r"C:\Windows\Fonts\msyh.ttc")
        _add(r"C:\Windows\Fonts\simhei.ttf")
        _add(r"C:\Windows\Fonts\simsun.ttc")
        _add("/System/Library/Fonts/PingFang.ttc")
        _add("/System/Library/Fonts/STHeiti Medium.ttc")
        _add("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")
        _add("/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf")
        _add("/usr/share/fonts/opentype/source-han-sans/SourceHanSansSC-Regular.otf")
        _add("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc")
        _add("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc")
        _add("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc")
        _add("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc")
        _add("/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf")
        # 不同 Linux 发行版的字体目录并不统一，最后做一次有边界的名称查找。
        font_roots = (
            "/usr/share/fonts", "/usr/local/share/fonts",
            os.path.expanduser("~/.fonts"), os.path.expanduser("~/.local/share/fonts"),
        )
        name_markers = (
            "notosanscjk", "sourcehansans", "wqy", "droidsansfallback",
            "sarasa", "unifont",
        )
        discovered = []
        for root in font_roots:
            if not os.path.isdir(root):
                continue
            try:
                for directory, _dirs, files in os.walk(root):
                    for filename in files:
                        lower = filename.lower()
                        if lower.endswith((".ttf", ".otf", ".ttc")) and any(
                            marker in lower for marker in name_markers
                        ):
                            discovered.append(os.path.join(directory, filename))
            except OSError:
                continue
        for path in sorted(discovered, key=lambda item: ("bold" not in item.lower(), item.lower())):
            _add(path)

        # 插件自带的 OFL 字体放在所有系统候选之后，只作为最终兜底。
        bundled_font = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
            "assets", "fonts", "NotoSansSC-VF.otf",
        )
        _add(bundled_font)

        for path in candidates:
            if os.path.isfile(path) and self._weekly_font_has_chinese(path):
                cache[cache_key] = path
                return path
        cache[cache_key] = None
        return None

    def _load_weekly_font(self, size, bold=False):
        from PIL import ImageFont
        font_path = self._find_weekly_font(bold=bold)
        if font_path:
            font = ImageFont.truetype(font_path, size=size)
            # 内置字体是可变字体，默认轴是 Thin；显式切到 Regular/Bold 才与
            # 原模板的层级一致。静态字体不支持该方法时直接忽略。
            try:
                font.set_variation_by_name("Bold" if bold else "Regular")
            except Exception:
                pass
            return font
        raise RuntimeError(
            "未找到可渲染中文的字体；Linux 请安装 Noto Sans CJK，"
            "或在 SUMMARY_CJK_FONT_PATH 中填写中文字体文件路径"
        )

    @staticmethod
    def _strip_weekly_emoji(text):
        return re.sub(r"^[\s📅📺🎬🎙🎤💬📢✍️📝✨⭐🌙📌🎢🧭🔀·|]+", "", text or "").strip()

    @classmethod
    def _clean_weekly_render_text(cls, text):
        """去掉字体画不出来的 emoji 和 LLM 夹带的 markdown 记号。"""
        s = cls._WEEKLY_EMOJI_RE.sub("", text or "")
        s = re.sub(r"\*{1,3}([^*\n]+)\*{1,3}", r"\1", s)  # **加粗** → 加粗
        s = re.sub(r"`([\w./ -]+)`", r"\1", s.replace("**", ""))  # 单个反引号多半是颜文字的一部分，留着
        return re.sub(r"[ \t]{2,}", " ", s).strip()

    @staticmethod
    def _text_width(draw, text, font):
        if not text:
            return 0
        box = draw.textbbox((0, 0), text, font=font)
        return box[2] - box[0]

    def _wrap_weekly_text(self, draw, text, font, max_width, indent=0):
        """按宽度折行，返回一行行文字。英文和数字不从中间断开，标点不放行首；``indent`` 是第一行少掉的宽度。"""
        lines = []
        for raw_line in str(text or "").splitlines():
            line = raw_line.strip()
            if not line:
                lines.append("")
                continue
            room, buf = max_width - indent, ""
            for word in _WORDS.findall(line):
                if self._text_width(draw, buf + word, font) <= room or (buf and word in _NO_LINE_START and buf[-1] not in _NO_LINE_START):
                    buf += word
                    continue
                if buf:
                    carry = ""
                    while len(buf) > 1 and buf[-1] in _NO_LINE_END:
                        buf, carry = buf[:-1], buf[-1] + carry
                    lines.append(buf.rstrip())
                    room, buf = max_width, carry
                for ch in word:  # 比一整行还长的词只能断开
                    if buf and self._text_width(draw, buf + ch, font) > room:
                        lines.append(buf)
                        room, buf = max_width, ""
                    buf += ch
                buf = buf.lstrip()
            if buf:
                lines.append(buf)
        return lines

    @staticmethod
    def _drop_missing_glyphs(text, font):
        """字体里没有的字会画成方框，不如不画。"""
        blank = font.getmask("\U0010ffff")
        blank = (blank.size, bytes(blank))
        missing = {
            ch for ch in set(text)
            if not ch.isspace() and (mask := font.getmask(ch)) and (mask.size, bytes(mask)) == blank
        }
        return "".join(ch for ch in text if ch not in missing) if missing else text

    def _parse_weekly_sections(self, summary):
        sections = []
        current_title = "本周摘要"
        current_lines = []
        stats_line = ""
        for raw in (summary or "").splitlines():
            line = raw.strip()
            if not line or set(line) <= {"━", "-", "—", "=", "*"}:
                continue
            clean = self._strip_weekly_emoji(line)
            # 标题行：📅 开头，或 markdown 标题/纯文字形式的「周报 xx.xx ~ xx.xx」
            md = re.match(r"^#{1,4}\s*(.+)$", clean)
            md_clean = self._strip_weekly_emoji(md.group(1)) if md else ""
            if line.startswith("📅") or re.match(r"^周报\b|^周报[\s|｜]", md_clean or clean):
                current_title = (md_clean or clean) or "周报"
                continue
            # 板块标题：emoji 前缀 / markdown 标题 / 单独一行的已知标题词
            bare = (md_clean or clean).rstrip("：:").replace("**", "").strip()
            is_header = (
                any(line.startswith(p) for p in ("📌", "🎢", "🧭", "🔀", "📺", "🎬", "🎙", "🎤", "💬", "📢", "✍"))
                or (md and bare)
                or bare in self._WEEKLY_KNOWN_TITLES
            )
            if is_header:
                if current_lines:
                    sections.append((current_title, "\n".join(current_lines).strip()))
                current_title = bare or clean or line
                current_lines = []
                continue
            if not stats_line and all(_STAT.match(part.strip()) for part in line.split("·")):
                stats_line = line
                continue
            current_lines.append(line)
        if current_lines:
            sections.append((current_title, "\n".join(current_lines).strip()))
        return stats_line, sections[:6]

    def _report_rows(self, draw, sections, font, max_width):
        """正文拆成一行行：(文字, 左边空出多少, 是不是小标题)。只有一整篇的是日记，每段开头空两格；分栏的每栏最多 7 行。"""
        rows = []
        single = len(sections) == 1
        for title, body in sections:
            body = self._drop_missing_glyphs(self._clean_weekly_render_text(body), font)
            if not single:
                if rows:
                    rows.append(("", 0, False))
                rows.append((self._clean_weekly_render_text(title) or "小记", 0, True))
            block = []
            for paragraph in filter(None, map(str.strip, body.splitlines())):
                # 信的抬头、落款不空格
                plain = not single or paragraph.startswith("—") or (len(paragraph) <= 14 and paragraph[-1] in "：:")
                indent = 0 if plain else self._text_width(draw, "空空", font)
                lines = self._wrap_weekly_text(draw, paragraph, font, max_width, indent)
                block += [(line, indent if index == 0 else 0, False) for index, line in enumerate(lines)]
            limit = 54 if single else 7
            if len(block) > limit:
                text, indent, _ = block[limit - 1]
                block = block[:limit - 1] + [(text[:-1].rstrip("，。、；：") + "…", indent, False)]
            rows += block or [("这里没写什么。", 0, False)]
        return rows

    def _draw_report_head(self, draw, left, right, top, is_daily, day, date_text, accent):
        """日报是日历头，周报是起止日期加这几天；返回头部画到哪。"""
        if is_daily:
            number = str(day.day)
            big = self._load_weekly_font(168, bold=True)
            box = draw.textbbox((0, 0), number, font=big)
            draw.text((left - box[0], top - box[1]), number, fill=accent, font=big)
            x, bottom = left + box[2] - box[0] + 34, top + box[3] - box[1]
            label = self._load_weekly_font(40, bold=True)
            draw.text((x, bottom - 110), f"{day.month}月", fill=INK, font=label)
            draw.text((x, bottom - 52), f"星期{DAY_NAMES[day.weekday()]}", fill=SOFT_INK, font=self._load_weekly_font(40))
            cell, gap = 28, 8
            x = right - cell * 7 - gap * 6
            for index, (pale, deep) in enumerate(DAY_COLORS):
                today = index == day.weekday()
                draw.rectangle((x, bottom - (cell * 2 if today else cell), x + cell, bottom), fill=deep if today else pale)
                x += cell + gap
            return bottom
        big = self._load_weekly_font(92, bold=True)
        text = date_text.replace(" ~ ", " – ")
        box = draw.textbbox((0, 0), text, font=big)
        draw.text((left - box[0], top - box[1]), text, fill=accent, font=big)
        y = top + box[3] - box[1] + 44
        cell = (right - left) / 8  # 七天前到今天，头尾都算
        font = self._load_weekly_font(28, bold=True)
        for index in range(8):
            date = day - timedelta(days=7 - index)
            pale, deep = DAY_COLORS[date.weekday()]
            x = left + cell * index
            draw.rectangle((round(x), y, round(x + cell) - 1, y + 60), fill=pale)
            draw.text((x + cell / 2, y + 30), f"{DAY_NAMES[date.weekday()]} {date.day}", fill=deep, font=font, anchor="mm")
        return y + 60

    def _draw_report_stats(self, draw, left, right, top, stats, accent):
        """数据版的几个总数：数字大，单位小；返回画到哪。"""
        number_font, label_font = self._load_weekly_font(64, bold=True), self._load_weekly_font(28)
        widths = [
            max(self._text_width(draw, number, number_font) + 8 + self._text_width(draw, unit, label_font), self._text_width(draw, name, label_font))
            for name, number, unit in stats
        ]
        gap = min(120, (right - left - sum(widths)) / max(1, len(stats) - 1))
        x = left
        for (name, number, unit), cell in zip(stats, widths):
            draw.text((x, top + 64), number, fill=accent, font=number_font, anchor="ls")
            draw.text((x + self._text_width(draw, number, number_font) + 8, top + 64), unit, fill=SOFT_INK, font=label_font, anchor="ls")
            draw.text((x, top + 108), name, fill=INK, font=label_font, anchor="ls")
            x += cell + gap
        return top + 116

    def _render_weekly_summary_image(self, summary, report_kind="weekly", date_text=None, day=None):
        """把日/周总结画成一页 PNG。失败时返回 None，不影响文本投递。``day`` 是日报说的那一天。"""
        try:
            from PIL import Image, ImageDraw
        except Exception as e:
            logger.warning(f"[BiliBot] 周总结图片渲染不可用（缺少Pillow）: {e}")
            return None
        try:
            os.makedirs(TEMP_IMAGE_DIR, exist_ok=True)
            width, edge, pad, line_h = 1080, 36, 76, 64
            left, right = edge + pad, width - edge - pad
            body_font, title_font = self._load_weekly_font(34), self._load_weekly_font(36, bold=True)

            is_daily = str(report_kind).lower() == "daily"
            day = day or datetime.now()
            date_text = date_text or f"{(day - timedelta(days=7)).strftime('%m.%d')} ~ {day.strftime('%m.%d')}"
            back, accent = DAY_COLORS[day.weekday()] if is_daily else WEEK_COLORS
            stats_line, sections = self._parse_weekly_sections(summary)
            stats = [match.groups() for part in stats_line.split("·") if (match := _STAT.match(part.strip()))]

            # 先量后画：头部画在临时画布上量高度，正文按行数算，纸的长短跟着内容走
            measure = ImageDraw.Draw(Image.new("RGB", (width, 640)))
            rows = self._report_rows(measure, sections, body_font, right - left)
            top = edge + 72

            def draw_head(draw):
                y = self._draw_report_head(draw, left, right, top, is_daily, day, date_text, accent)
                return self._draw_report_stats(draw, left, right, y + 48, stats, accent) if stats else y

            first_line = draw_head(measure) + 40
            count = max(len(rows), 8)
            height = first_line + count * line_h + 72 + edge

            img = Image.new("RGB", (width, height), back)
            draw = ImageDraw.Draw(img)
            draw.rectangle((edge, edge, width - edge - 1, height - edge - 1), fill=PAPER)
            draw_head(draw)
            for index in range(count):
                y = first_line + (index + 1) * line_h
                draw.line((left, y, right, y), fill=RULE, width=2)
                if index < len(rows):
                    text, indent, is_title = rows[index]
                    draw.text((left + indent, y - 17), text, fill=accent if is_title else INK, font=title_font if is_title else body_font, anchor="ls")

            path = os.path.join(TEMP_IMAGE_DIR, f"{'daily' if is_daily else 'weekly'}_summary_{int(time.time())}.png")
            img.save(path, "PNG", optimize=True)
            logger.info(f"[BiliBot] 周总结图片已渲染: {path}")
            return path
        except Exception as e:
            logger.warning(f"[BiliBot] 周总结图片渲染失败: {e}", exc_info=True)
            return None
