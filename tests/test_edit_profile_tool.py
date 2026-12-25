"""主人让 Bot 改画像：印象、事实、标签能改能删；私信里知道的不会一改就变公开；只有管理员私聊能用。"""
import os
import tempfile
import types
import unittest
from pathlib import Path

from test_autonomous_ranges import _install_astrbot_stub

_install_astrbot_stub()

from core.domain.affection import Affection
from core.domain.user_profiles import UserProfiles
from core.settings import Settings
from core.storage.json_file import JsonFile
from core.tools import create_tools, profile
from core.tools._kit import ToolKit


class EditProfileTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        file = lambda name: JsonFile(os.path.join(folder.name, name))  # noqa: E731
        self.profiles = UserProfiles(file("user_profiles.json"))
        self.affection = Affection(file("affection.json"), lambda _uid: False, file("reached.json"))
        self.plugin = types.SimpleNamespace(
            settings=Settings({"OWNER_MID": "1"}), config={}, user_profiles=self.profiles, affection=self.affection)
        self.profiles.update("42", username="小明同学", impression="爱看木工", new_facts=["在学木工", "养了一只猫"],
                             new_tags=["木工"], source_scope="bili_comment")
        self.profiles.update("42", new_facts=["在准备考研"], new_tags=["考研"], source_scope="bili_dm")
        self.profiles.update("43", username="小明二号", source_scope="bili_comment")
        tool_class, = profile.build(ToolKit(self.plugin))
        self.tool = tool_class()

    async def edit(self, user_id="42", **kwargs):
        return await self.tool.call(None, user_id=user_id, **kwargs)

    def public(self, uid="42"):
        return self.profiles.context(uid, "bili_comment")

    def dm(self, uid="42"):
        return self.profiles.context(uid, "bili_dm")

    async def test_view_lists_everything_and_changes_nothing(self):
        before = self.profiles.all()
        text = await self.edit()
        for part in ("小明同学", "印象：爱看木工", "- 在学木工", "- 在准备考研（只在私信里用）", "考研（只在私信里用）"):
            self.assertIn(part, text)
        self.assertEqual(self.profiles.all(), before)

    async def test_edit_impression_facts_and_tags(self):
        text = await self.edit(impression="手很巧", add_facts=["开了木工店"], remove_facts=["在学木工"],
                               add_tags=["手工"], remove_tags=["木工"])
        self.assertIn("原来是：爱看木工", text)
        shown = self.public()
        for part in ("印象：手很巧", "开了木工店", "手工", "养了一只猫"):
            self.assertIn(part, shown)
        self.assertNotIn("在学木工", shown)
        self.assertNotIn("爱看木工", self.dm())

    async def test_correcting_a_private_fact_keeps_it_out_of_public_comments(self):
        text = await self.edit(remove_facts=["准备考研"], add_facts=["考研上岸了"])
        self.assertIn("只在私信里用", text)
        self.assertNotIn("考研上岸了", self.public())
        self.assertIn("考研上岸了", self.dm())

    async def test_adding_an_existing_private_fact_does_not_publish_it(self):
        await self.edit(add_facts=["在准备考研"])
        self.assertNotIn("在准备考研", self.public())
        await self.edit(add_facts=["在准备考研"], private=False)
        self.assertIn("在准备考研", self.public())

    async def test_private_impression_stays_private_and_wins_in_dm(self):
        await self.edit(impression="私下很爱撒娇", private=True)
        self.assertIn("印象：爱看木工", self.public())
        self.assertIn("印象：私下很爱撒娇", self.dm())
        await self.edit(impression="私下其实很稳重")  # 不说就跟着原来那条
        self.assertIn("印象：爱看木工", self.public())
        self.assertIn("印象：私下其实很稳重", self.dm())
        await self.edit(impression="靠谱的人", private=False)
        self.assertIn("印象：靠谱的人", self.public())
        self.assertIn("印象：靠谱的人", self.dm())

    async def test_marker_copied_back_by_the_model_still_matches(self):
        await self.edit(remove_facts=["在准备考研（只在私信里用）"])
        self.assertNotIn("考研", "".join(self.profiles.get("42")["facts"]))

    async def test_unclear_removal_is_reported_and_not_guessed(self):
        self.profiles.update("42", new_facts=["养了一只狗"])
        text = await self.edit(remove_facts=["养了一只", "会弹琴"])
        self.assertIn("没删掉", text)
        self.assertEqual(len(self.profiles.get("42")["facts"]), 4)

    async def test_too_long_text_changes_nothing(self):
        text = await self.edit(add_facts=["长" * 81], remove_facts=["在学木工"])
        self.assertIn("没有改", text)
        self.assertIn("在学木工", self.profiles.get("42")["facts"])

    async def test_full_list_says_what_was_pushed_out(self):
        text = await self.edit(add_facts=[f"第{i}件事" for i in range(18)])
        self.assertIn("最早的挤掉了：在学木工", text)
        self.assertEqual(len(self.profiles.get("42")["facts"]), 20)

    async def test_lookup_by_name(self):
        self.assertIn("UID:42", await self.edit("小明同学"))
        both = await self.edit("小明", impression="x")
        self.assertIn("UID:42", both)
        self.assertIn("UID:43", both)
        self.assertEqual(self.profiles.get("42")["impression"], "爱看木工")
        self.assertIn("没有叫", await self.edit("谁"))

    async def test_chat_account_is_not_taken_for_a_uid(self):
        context = types.SimpleNamespace(context=types.SimpleNamespace(
            event=types.SimpleNamespace(get_sender_id=lambda: "10001")))
        text = await self.tool.call(context, user_id="10001", add_facts=["喜欢猫"])
        self.assertIn("不是 B站 UID", text)
        self.assertNotIn("10001", self.profiles)
        self.assertIn("新建了一份", await self.tool.call(context, user_id="10002", add_facts=["喜欢猫"]))
        self.assertNotIn("新建了一份", await self.tool.call(context, user_id="1", add_facts=["喜欢猫"]))

    async def test_person_the_owner_asked_to_remember_survives_the_nightly_cleanup(self):
        await self.edit("777", remove_facts=["没有的事"])
        self.assertNotIn("777", self.profiles)
        await self.edit("777", add_facts=["主人的同事"])
        self.assertIn("主人的同事", self.public("777"))
        self.profiles.forget(self.affection.reached_profile_line)
        self.assertIn("777", self.profiles)
        self.assertNotIn("43", self.profiles)


class AccessTests(unittest.TestCase):
    def test_only_admin_in_private_chat(self):
        from core.layered_runtime import LayeredRuntime
        from core.security import Role, Scope
        from core.security.identity import Caller
        with tempfile.TemporaryDirectory() as folder:
            runtime = LayeredRuntime({}, Path(folder) / "x.db")
            runtime.register_tools([types.SimpleNamespace(name="bili_edit_profile", description="", parameters={}, call=None)])
            spec = runtime.tool_gate.get("bili_edit_profile")
            for role, scope, allowed in (
                (Role.ADMIN, Scope.QQ_PRIVATE, True), (Role.ADMIN, Scope.QQ_GROUP, False),
                (Role.ADMIN, Scope.COMMENT, False), (Role.TRUSTED, Scope.QQ_PRIVATE, False),
            ):
                with self.subTest(role=role, scope=scope):
                    caller = Caller(actor_id="qq:1", display_name="", role=role, scope=scope)
                    self.assertEqual(runtime.tool_gate.authorize(spec, caller).allowed, allowed)

    def test_tool_is_registered(self):
        plugin = types.SimpleNamespace(settings=Settings({}), config={})
        self.assertIn("bili_edit_profile", [tool.name for tool in create_tools(plugin)])


if __name__ == "__main__":
    unittest.main()
