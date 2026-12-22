"""删自己发的动态：发的时候记下B站给的编号；没记的去自己空间按正文找；删了只标已删除，结果未知不再删。
另外：发没发出去不确定的动态要记下来、那条想法作废，免得下一轮把同一件事再发一遍。"""

import json
import os
import tempfile
import types
import unittest
from datetime import datetime

from activity_parts import ListLog
from test_webui_interest import _install_astrbot_stub

_install_astrbot_stub()

from core.app import BotApp
from core.domain.dynamic_log import DynamicLog
from core.infra.bili.dynamics import _keep_id
from core.runtime import EventRuntime, WriteResultUnknownError
from core.storage.activity_log import ActivityLogs
from core.web import today

TODAY = datetime.now().strftime("%Y-%m-%d")


def _post(body):
    async def json(default=None):
        return body

    today.request = types.SimpleNamespace(query={}, json=json)


class KeepIdTests(unittest.TestCase):
    def test_both_publish_responses(self):
        state = {}
        _keep_id(state, {"code": 0, "data": {"dyn_id_str": "1001", "dyn_id": 1001}})
        self.assertEqual(state, {"id": "1001"})
        state = {}
        _keep_id(state, {"code": 0, "data": {"dynamic_id": 1002, "dynamic_id_str": "1002"}})
        self.assertEqual(state, {"id": "1002"})
        state = {}
        _keep_id(state, {"code": 0, "data": {}})
        _keep_id(state, {"code": 0, "data": None})
        _keep_id(None, {"code": 0, "data": {"dyn_id_str": "1"}})
        self.assertEqual(state, {})


class ActivityLogUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.temp.cleanup()

    def _check(self, log):
        log.append({"time": f"{TODAY} 10:00", "text": "一"})
        log.append({"time": f"{TODAY} 11:00", "text": "二"})
        changed = log.update(TODAY, lambda item: item["text"] == "二", {"delete_state": "succeeded"})
        self.assertEqual(changed["delete_state"], "succeeded")
        self.assertEqual([item.get("delete_state") for item in log.on_day(TODAY)], [None, "succeeded"])
        self.assertIsNone(log.update(TODAY, lambda item: item["text"] == "三", {"x": 1}))
        self.assertIsNone(log.update("2000-01-01", lambda item: True, {"x": 1}))

    def test_sqlite(self):
        logs = ActivityLogs(self.temp.name)
        logs.connect(os.path.join(self.temp.name, "db.sqlite3"))
        self._check(logs.dynamic)

    def test_json_fallback(self):
        self._check(ActivityLogs(self.temp.name).dynamic)

    def test_reimporting_old_json_does_not_duplicate_a_changed_row(self):
        entry = {"time": f"{TODAY} 10:00", "text": "一"}
        with open(os.path.join(self.temp.name, "dynamic_log.json"), "w", encoding="utf-8") as f:
            json.dump([entry], f)
        db = os.path.join(self.temp.name, "db.sqlite3")
        logs = ActivityLogs(self.temp.name)
        logs.connect(db)
        logs.dynamic.update(TODAY, lambda item: True, {"delete_state": "succeeded"})
        again = ActivityLogs(self.temp.name)
        again.connect(db)
        self.assertEqual(again.dynamic.on_day(TODAY), [{**entry, "delete_state": "succeeded"}])


class DeleteDynamicTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.rows = [
            {"time": f"{TODAY} 09:00", "text": "有编号的", "posted_id": "500"},
            {"time": f"{TODAY} 10:00", "text": "重复的"},
            {"time": f"{TODAY} 10:30", "text": "重复的"},
        ]
        self.log = DynamicLog(ListLog(self.rows))
        self.deletes, self.searches = [], []
        self.delete_result = (True, "")
        self.space = {"重复的": ["702", "701"]}

        async def delete_dynamic(dyn_id):
            self.deletes.append(dyn_id)
            if isinstance(self.delete_result, Exception):
                raise self.delete_result
            return self.delete_result

        async def find_own_dynamics(text):
            self.searches.append(text)
            return list(self.space.get(text, []))

        # 用真的 BotApp：假 app 上的名字和真的对不上时测不出来
        self.plugin = types.SimpleNamespace(
            dynamic_log=self.log, event_runtime=EventRuntime(),
            bili_dynamics=types.SimpleNamespace(_delete_dynamic=delete_dynamic, find_own_dynamics=find_own_dynamics))
        self.plugin.app = BotApp(self.plugin)

    async def _delete(self, ref):
        _post({"date": TODAY, "ref": ref})
        return await today.handle_delete_dynamic(self.plugin)

    def _listed(self):
        return [today._dynamic(item) for item in self.rows]

    async def test_with_id_deletes_directly_and_only_once(self):
        response = await self._delete("500")
        self.assertEqual(response["data"]["delete_state"], "succeeded")
        self.assertEqual((self.deletes, self.searches), (["500"], []))
        self.assertEqual(self._listed()[0]["delete_state"], "succeeded")
        await self._delete("500")
        self.assertEqual(self.deletes, ["500"])

    async def test_duplicates_without_id_pick_different_dynamics(self):
        first, second = (item["ref"] for item in self._listed()[1:])
        self.assertNotEqual(first, second)
        await self._delete(first)
        await self._delete(second)
        self.assertEqual(self.deletes, ["702", "701"])
        self.assertEqual([row.get("posted_id") for row in self.rows[1:]], ["702", "701"])
        self.assertEqual([row.get("delete_state") for row in self.rows[1:]], ["succeeded", "succeeded"])

    async def test_not_found_on_space(self):
        self.space = {}
        response = await self._delete(self._listed()[1]["ref"])
        self.assertEqual(response["status"], "error")
        self.assertEqual(self.deletes, [])

    async def test_unknown_result_is_not_retried(self):
        self.delete_result = WriteResultUnknownError("timeout")
        self.assertEqual((await self._delete("500"))["data"]["delete_state"], "unknown")
        self.delete_result = (True, "")
        await self._delete("500")
        self.assertEqual(self.deletes, ["500"])
        self.assertEqual(self._listed()[0]["delete_state"], "unknown")

    async def test_failed_can_retry(self):
        self.delete_result = (False, "cookie")
        response = await self._delete("500")
        self.assertIn("Cookie", response["message"])
        self.delete_result = (True, "")
        self.assertEqual((await self._delete("500"))["data"]["delete_state"], "succeeded")
        self.assertEqual(self.deletes, ["500", "500"])

    async def test_bad_request(self):
        _post({"date": "昨天", "ref": "500"})
        self.assertEqual((await today.handle_delete_dynamic(self.plugin))["status"], "error")
        self.assertEqual((await self._delete("nope"))["status"], "error")
        self.assertEqual(self.deletes, [])


if __name__ == "__main__":
    unittest.main()
