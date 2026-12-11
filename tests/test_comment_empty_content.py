"""评论/@ 通知正文为空时按 rpid 补查正文（issue #131）。"""
import types
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from test_autonomous_ranges import _install_astrbot_stub  # noqa: F401  先装 astrbot 桩
from reply_parts import ReplyParts
from core.features.comment_reply import CommentTurn
from core.infra.bili.comments import BILI_REPLY_DETAIL_URL
from core.runtime import EventState


def _turn(content="", rpid="322700294625", source="at"):
    item = {"mid": "1", "username": "老板", "content": content, "oid": 123, "rpid": rpid,
            "comment_type": 1, "thread_id": "t", "source": source, "at_id": "77"}
    return CommentTurn(item=item, runtime_event=None, claim=SimpleNamespace(event_key="k"))


def _bot(detail):
    bot = ReplyParts()
    bot.config = {}
    bot.event_runtime = SimpleNamespace(transition=AsyncMock())
    bot.security_log = types.SimpleNamespace(record=lambda *a: None)
    bot.reply_gate._daily_reply_limit_reached = lambda _: False
    bot.blocklist = SimpleNamespace(contains=lambda _mid: False)
    bot.affection = SimpleNamespace(score=lambda _mid: 0, level=lambda _score, _mid: "stranger")
    bot.roles = SimpleNamespace(is_owner=lambda _mid: False, always_reply=lambda _mid: False)
    bot.bili_comments._get_comment_detail = AsyncMock(return_value=detail)
    return bot


class EmptyContentBackfillTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_at_notification_is_backfilled_and_admitted(self):
        bot = _bot({"message": "@机器人 这个视频你看过吗", "pictures": []})
        turn = _turn()
        self.assertTrue(await bot.comment_reply._admit_comment(turn))
        self.assertEqual(turn.content, "这个视频你看过吗")
        self.assertIn("补正文", turn.path)
        bot.bili_comments._get_comment_detail.assert_awaited_once_with(123, "322700294625", 1)

    async def test_picture_only_comment_goes_on_to_image_stage(self):
        bot = _bot({"message": "@机器人", "pictures": ["https://i0.hdslb.com/a.jpg"]})
        turn = _turn()
        self.assertTrue(await bot.comment_reply._admit_comment(turn))
        self.assertEqual(turn.content, "[图片]")

    async def test_still_empty_is_ignored_with_specific_reason(self):
        bot = _bot(None)
        turn = _turn()
        self.assertFalse(await bot.comment_reply._admit_comment(turn))
        bot.event_runtime.transition.assert_awaited_once_with("k", EventState.IGNORED, "empty_content")

    async def test_missing_rpid_is_not_looked_up(self):
        bot = _bot({"message": "x", "pictures": []})
        turn = _turn(content="有字", rpid="")
        self.assertFalse(await bot.comment_reply._admit_comment(turn))
        bot.bili_comments._get_comment_detail.assert_not_awaited()
        bot.event_runtime.transition.assert_awaited_once_with("k", EventState.IGNORED, "missing_reply_id")

    async def test_notification_with_content_is_not_looked_up(self):
        bot = _bot(None)
        turn = _turn(content="正常的评论")
        self.assertTrue(await bot.comment_reply._admit_comment(turn))
        bot.bili_comments._get_comment_detail.assert_not_awaited()


class CommentDetailApiTests(unittest.IsolatedAsyncioTestCase):
    async def _detail(self, payload, rpid=5):
        from core.infra.bili.comments import BiliComments
        api = BiliComments.__new__(BiliComments)
        calls = []

        async def http_get(url, params=None, **_):
            calls.append((url, params))
            if isinstance(payload, Exception):
                raise payload
            return payload, None

        api._http_get = http_get
        return await api._get_comment_detail(1, rpid, 1), calls

    async def test_matches_root_or_sub_reply_by_rpid(self):
        data = {"code": 0, "data": {"root": {"rpid": 4, "content": {"message": "楼主"},
                                             "replies": [{"rpid": 5, "content": {"message": "楼中楼",
                                                                                 "pictures": [{"img_src": "p"}]}}]}}}
        got, calls = await self._detail(data)
        self.assertEqual(got, {"message": "楼中楼", "pictures": ["p"]})
        self.assertEqual(calls[0][0], BILI_REPLY_DETAIL_URL)
        got, _ = await self._detail(data, rpid=4)
        self.assertEqual(got, {"message": "楼主", "pictures": []})

    async def test_not_found_or_error_returns_none(self):
        self.assertIsNone((await self._detail({"code": 0, "data": {"root": {"rpid": 4}}}))[0])
        self.assertIsNone((await self._detail({"code": 12022, "message": "已经被删除了"}))[0])
        self.assertIsNone((await self._detail(ConnectionError("断网")))[0])


if __name__ == "__main__":
    unittest.main()
