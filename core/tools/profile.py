"""主人让 Bot 改它对某个人的画像：印象、记下的事、标签。只给管理员，且只在 QQ 私聊这类信得过的地方。"""
from astrbot.api import logger
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import FunctionTool, ToolExecResult
from astrbot.core.astr_agent_context import AstrAgentContext
from pydantic import Field
from pydantic.dataclasses import dataclass

# 画像每次回复都带进提示词，太长的不收，让模型自己缩短
IMPRESSION_MAX, FACT_MAX, TAG_MAX = 200, 80, 20
_DM_MARK = "（只在私信里用）"


def _texts(value):
    """模型有时把一条直接写成字符串，或者把列出来时加的标注一起抄回来；空的丢掉，换行压成空格。"""
    items = value if isinstance(value, list) else [value]
    texts = (" ".join(str(item or "").split()).removesuffix(_DM_MARK) for item in items)
    return list(dict.fromkeys(text for text in texts if text))


def _describe(uid, profile):
    """现在记了什么，原文照列，好让模型照着删；只在私信里用的标出来。"""
    if not profile:
        return f"UID:{uid} 现在没有画像。"

    def mark(text, scopes):
        return f"{text}{_DM_MARK}" if scopes.get(text) == "bili_dm" else text

    impressions = profile["impressions"]
    lines = [f"UID:{uid} {profile.get('username') or '（不知道昵称）'} 现在的画像"]
    if impressions.get("bili_comment"):
        lines.append(f"印象：{impressions['bili_comment']}")
    if impressions.get("bili_dm"):
        lines.append(f"印象{_DM_MARK}：{impressions['bili_dm']}")
    if profile["facts"]:
        lines.append("记下的事：")
        lines.extend(f"- {mark(fact, profile['fact_scopes'])}" for fact in profile["facts"])
    if profile["tags"]:
        lines.append("标签：" + "、".join(mark(tag, profile["tag_scopes"]) for tag in profile["tags"]))
    if len(lines) == 1:
        lines.append("印象、记下的事、标签都是空的。")
    return "\n".join(lines)


def build(kit):
    app = kit.app

    def find_uid(who):
        """返回 (UID, 说明)；找不到或有好几个时 UID 为空。"""
        who = who.strip()
        if who.isdigit():
            return who, ""
        names = {uid: str((p or {}).get("username") or "") for uid, p in app.user_profiles.all().items()}
        hits = [uid for uid, name in names.items() if name and name.lower() == who.lower()]
        hits = hits or [uid for uid, name in names.items() if who.lower() in name.lower()]
        if len(hits) == 1:
            return hits[0], ""
        if not hits:
            return "", f"画像里没有叫「{who}」的人，请让对方给 UID。"
        listed = "、".join(f"{names[uid]}(UID:{uid})" for uid in hits[:5])
        return "", f"「{who}」对上了 {len(hits)} 个人：{listed}。问清楚是哪个，再用 UID 调用。"

    @dataclass
    class EditProfileTool(FunctionTool[AstrAgentContext]):
        name: str = "bili_edit_profile"
        description: str = (
            "View or edit what you remember about a Bilibili user (your impression, facts, tags) when the owner "
            "asks you to. Call with only user_id to see the current entries; copy the original text when removing. "
            f"To correct a fact, remove the old one and add the new one. The owner's UID is {kit.owner_uid}."
        )
        parameters: dict = Field(default_factory=lambda: {
            "type": "object",
            "properties": {
                "user_id": {"type": "string", "description": "Bilibili UID (not a QQ number) or nickname"},
                "impression": {"type": "string", "description": f"new overall impression, replaces the old one, within {IMPRESSION_MAX} characters"},
                "add_facts": {"type": "array", "items": {"type": "string"}, "description": f"facts to remember, each within {FACT_MAX} characters"},
                "remove_facts": {"type": "array", "items": {"type": "string"}, "description": "facts to delete"},
                "add_tags": {"type": "array", "items": {"type": "string"}, "description": "short words: hobbies or traits"},
                "remove_tags": {"type": "array", "items": {"type": "string"}, "description": "tags to delete"},
                "private": {"type": "boolean", "description": (
                    "true: only used in private messages, never in public comments; good for personal things. "
                    "Omit to follow the entry being changed (new entries are usable in public comments)."
                )},
            },
            "required": ["user_id"],
        })

        @staticmethod
        def _sender_id(context):
            try:
                return str(context.context.event.get_sender_id() or "")
            except Exception:
                return ""

        async def call(self, context: ContextWrapper[AstrAgentContext], **kwargs) -> ToolExecResult:
            who = str(kwargs.get("user_id") or "").strip()
            if not who:
                return "请提供要改谁的画像（UID 或昵称）。"
            uid, problem = find_uid(who)
            if not uid:
                return problem
            known = uid in app.user_profiles or app.affection.known(uid) or uid == str(kit.owner_uid)
            if not known and uid == self._sender_id(context):
                return f"{uid} 是对方的聊天账号，不是 B站 UID。主人的 B站 UID 是 {kit.owner_uid}。"
            impression = (_texts(kwargs.get("impression")) or [""])[0]
            add_facts, remove_facts = _texts(kwargs.get("add_facts")), _texts(kwargs.get("remove_facts"))
            add_tags, remove_tags = _texts(kwargs.get("add_tags")), _texts(kwargs.get("remove_tags"))
            if not any((impression, add_facts, remove_facts, add_tags, remove_tags)):
                return _describe(uid, app.user_profiles.get(uid))
            for label, texts, limit in (("印象", [impression], IMPRESSION_MAX), ("事实", add_facts, FACT_MAX), ("标签", add_tags, TAG_MAX)):
                long = next((text for text in texts if len(text) > limit), "")
                if long:
                    return f"没有改：{label}「{long[:20]}…」太长，最多 {limit} 字，缩短后再调用。"

            private = kwargs.get("private")
            report = app.user_profiles.edit(
                uid, impression=impression, add_facts=add_facts, remove_facts=remove_facts,
                add_tags=add_tags, remove_tags=remove_tags, private=private if isinstance(private, bool) else None,
            )
            written = bool(impression or report["added"])
            if written:
                app.affection.allow_profile(uid)
            logger.info(
                f"[BiliBot] 🪪 主人改了画像 UID:{uid}：印象{'换了' if impression else '没动'}，"
                f"加 {len(report['added'])} 条，删 {len(report['removed'])} 条"
            )
            lines = []
            if written and not known:
                lines.append(f"以前没有 UID:{uid} 的记录，新建了一份，和对方确认一下是不是 B站 UID。")
            if impression:
                lines.append("印象换好了" + (f"，原来是：{report['impression_before']}" if report["impression_before"] else ""))
            if report["added"]:
                lines.append("加了：" + "；".join(report["added"]))
            if report["removed"]:
                lines.append("删了：" + "；".join(report["removed"]))
            if report["unmatched"]:
                lines.append("没删掉（对不上，或者对上了好几条，照下面的原文再试）：" + "；".join(report["unmatched"]))
            if report["pushed_out"]:
                lines.append("记满了，最早的挤掉了：" + "；".join(report["pushed_out"]))
            if written and report["private"]:
                lines.append("新写的只在私信里用，公开评论里不会提。")
            return "\n".join(lines or ["没有变化，要记的本来就有。"]) + "\n\n" + _describe(uid, app.user_profiles.get(uid))

    return EditProfileTool,
