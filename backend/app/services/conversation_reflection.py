"""Turn a selected, completed record into a lesson only after the user approves it."""
import hashlib
import re
from uuid import NAMESPACE_URL, UUID, uuid5

from app.schemas.conversation import MessageLink, MessageReply
from app.schemas.knowledge import KnowledgeWrite
from app.services import journal, knowledge
from app.services import conversation_drafts
from app.services.conversation_knowledge import node_link

START = {
    "从这段工作提炼一条经验", "从这段工作中提炼一条经验", "从这条记录提炼一条经验", "从这段工作提炼心得",
    "提炼这段工作的经验", "提炼心得", "提炼经验", "提炼工作心得",
    "draft a lesson from this record", "reflect on this record",
}
CANDIDATES = {"找最近可记心得的记录", "查看待提炼记录", "最近有哪些记录可提炼", "find recent records to reflect on"}
SAVE = {"保存这条", "确认保存", "保存这条心得", "save this lesson", "save this"}
CANCEL = {"取消草稿", "放弃草稿", "取消", "算了", "discard this draft", "cancel draft"}
REPLACE = re.compile(r"(?:改成|改为|改写为|我的(?:做法|经验|心得)是|change (?:it )?to|replace it with)\s*[：:]?\s*(.+)", re.I | re.S)
EVIDENCE = re.compile(r"(?:我(?:们)?(?:先|用|发现|验证|确认|改为)|先.{1,60}(?:再|后)|经(?:过)?验证|结果(?:是|为)|"
                      r"\b(?:i|we) (?:found|learned|verified|tested|used|agreed|confirmed|switched|first)\b|"
                      r"\b(?:tests?|checks?) passed\b)", re.I)
LABELLED = re.compile(r"(?:^|[\n;；。])\s*(?:做法|方法|经验|心得|结果|收获|结论|lesson|approach|result|finding)"
                      r"\s*[:：]\s*([^\n;；]+)", re.I)


def quote_from_note(note):
    if not note:
        return None
    explicit = LABELLED.search(note)
    if explicit:
        quote = explicit[1].strip()
        return quote if 2 <= len(quote) <= 1000 else None
    for sentence in re.split(r"[\n;；]", note):
        quote = sentence.strip()
        if 5 <= len(quote) <= 1000 and EVIDENCE.search(quote):
            return quote
    return None


def signature(source):
    return hashlib.sha256(source.model_dump_json().encode()).hexdigest()


def context_args(draft):
    return dict(context_node_id=draft.get("node"), context_source_type=draft["type"], context_source_id=draft["source"])


def candidate_reply(draft, prefix=""):
    english = draft["language"] == "en"
    if draft["candidate"]:
        msg = (f"Draft lesson:\n{draft['candidate']}\nReply “Save this lesson” or “Change it to …”."
               if english else f"心得草稿\n{draft['candidate']}\n回复「保存这条」即可关联原记录，也可以回复「改成：……」。")
    else:
        msg = ("What is one thing you did in this session that you would repeat next time?"
               if english else "下次做同类工作时，你想保留这次的哪一个具体做法？")
    where = (f"Filed under “{draft['node_title']}”.\n" if english else f"归入「{draft['node_title']}」。\n") if draft.get("node_title") else ""
    reply = MessageReply(status="clarify", message=(prefix + "\n" if prefix else "") + where + msg, **context_args(draft))
    reply._pending = draft
    return reply


async def candidates(db, uid, en=False):
    rows = await knowledge.list_source_candidates(db, uid, limit=6)
    links = []
    for r in rows:
        start = (r.start_time + journal.BEIJING).strftime("%H:%M")
        end = (r.end_time + journal.BEIJING).strftime("%H:%M")
        note = (r.note or ("Time record" if en else "时间记录"))[:90]
        links.append(MessageLink(label=f"{r.day} {start}–{end} · {note}",
                                 href=f"/conversation?intent=knowledge&source_type={r.source_type}&source_id={r.source_id}&day={r.day}"))
    if rows:
        msg = ("Choose a completed record to reflect on." if en else "最近七天有这些尚未关联知识的已完成记录。选择一条再提炼。")
    else:
        msg = ("No eligible unlinked records in the last seven days." if en else "最近七天没有找到尚未关联知识的已完成记录。")
    return MessageReply(status="answer", message=msg, links=links)


async def start(db, uid, command, recent, en):
    typ, source_id = command.context_source_type, command.context_source_id
    if source_id is None and recent and not command.context_node_id:
        typ, source_id = recent.context_source_type, recent.context_source_id
    if source_id is None:
        choices = await candidates(db, uid, en)
        choices.status = "clarify"
        choices.message = ("Which completed time record should be the source?" if en else "你希望从哪一条已完成记录中提炼？") + "\n" + choices.message
        return choices
    source = await knowledge.get_source(db, uid, typ, source_id)
    parent = await knowledge.get_node(db, uid, command.context_node_id) if command.context_node_id else None
    token = str(command.client_message_id)
    draft = dict(flow="reflection", origin=token, turn=token, head=token, closed=False,
                 language="en" if en else "zh", type=typ, source=str(source_id),
                 node=str(parent.id) if parent else None, node_title=parent.title if parent else None,
                 signature=signature(source), candidate=quote_from_note(source.note))
    label = (source.note or ("Time record" if en else "时间记录"))[:220]
    return candidate_reply(draft, f"Source: {label}" if en else f"原始记录「{label}」。")


async def continue_draft(db, uid, command, draft, action, body=None):
    en = draft["language"] == "en"
    # The account lock serializes replies. Older tabs cannot save a superseded
    # preview or revive a discarded draft by replying to its original turn.
    root = await conversation_drafts.current_root(db, uid, draft)
    if not root:
        return MessageReply(status="clarify", message="This draft changed or was closed. Open its latest turn."
                            if en else "这份草稿已经更新或结束。请查看最新一条草稿。")
    if ((command.context_node_id and str(command.context_node_id) != draft["node"]) or
            (command.context_source_id and (str(command.context_source_id), command.context_source_type) != (draft["source"], draft["type"]))):
        return MessageReply(status="clarify", message="Select the draft's original source." if en else "当前选择与草稿来源不同，请重新选择。")
    token = str(command.client_message_id)
    if action == "cancel":
        conversation_drafts.advance(root, token, closed=True)
        return MessageReply(status="answer", message="Draft discarded." if en else "已放弃这份心得草稿。")
    source = await knowledge.get_source(db, uid, draft["type"], UUID(draft["source"]))
    current = {**draft, "turn": token, "head": token}
    checked = signature(source)
    if checked != draft["signature"]:
        current.update(candidate=quote_from_note(source.note), signature=checked)
        conversation_drafts.advance(root, token)
        return candidate_reply(current, "The source changed. Review this updated draft." if en else "原始记录有更新，请重新核对。")
    if action == "save" and current["candidate"]:
        body = current["candidate"]
        node_id = uuid5(NAMESPACE_URL, f"timet:reflection:{uid}:{draft['origin']}")
        node = await knowledge.put_node(db, uid, node_id, KnowledgeWrite(
            kind="insight", title=body.splitlines()[0][:80], body=body, parent_id=draft["node"],
            source_type=draft["type"], source_id=source.source_id))
        conversation_drafts.advance(root, token, closed=True)
        return MessageReply(status="saved", message="Saved your lesson with its original time record." if en else "心得已保存，并已关联原始时间记录。",
                            links=[node_link(node)], context_node_id=node.id,
                            context_source_type=draft["type"], context_source_id=source.source_id)
    if action == "replace" and body:
        current["candidate"] = body.strip()
    conversation_drafts.advance(root, token)
    return candidate_reply(current)


async def respond(db, uid, text, command, recent, pending, *, fallback=False):
    key = text.strip().rstrip("。.!！?？").casefold()
    en = bool(re.match("[A-Za-z]", text))
    if not fallback:
        if key in CANDIDATES:
            return await candidates(db, uid, en)
        if key in START:
            return await start(db, uid, command, recent, en)
    if not pending or pending.get("flow") != "reflection":
        return None
    if fallback:
        if (not pending["candidate"] and 2 <= len(text) <= 1200 and not text.endswith(("?", "？"))
                and key not in {"是的", "好的", "完成", "ok", "yes", "no"}):
            return await continue_draft(db, uid, command, pending, "replace", text)
        return None
    if key in CANCEL and not text.endswith(("?", "？")):
        return await continue_draft(db, uid, command, pending, "cancel")
    if key in SAVE and not text.endswith(("?", "？")):
        return await continue_draft(db, uid, command, pending, "save")
    m = REPLACE.fullmatch(text)
    if m:
        return await continue_draft(db, uid, command, pending, "replace", m[1])
    return None
