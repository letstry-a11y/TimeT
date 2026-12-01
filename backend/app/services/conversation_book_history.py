"""Identify explicitly named books in completed original records, one confirmed citation at a time."""
import re
from datetime import datetime
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, select

from app.models.knowledge import KnowledgeNode, KnowledgeSource
from app.schemas.conversation import MessageLink, MessageReply
from app.schemas.knowledge import KnowledgeWrite
from app.services import conversation_drafts, knowledge
from app.services.conversation_clock import number
from app.services.conversation_knowledge import LABEL, STATUS, node_link
from app.services.conversation_reflection import signature
from app.services.conversation_source_choices import source_label

START = {"从历史阅读记录找书", "从历史阅读记录中找书", "find books in my reading history"}
PICK = re.compile(r"(?:选(?:择)?\s*)?第?\s*([0-9一二两三四五六七八九十]{1,3})\s*(?:本|条|项)?|"
                  r"(?:pick|choose|select)\s+(?:book\s+)?#?(\d{1,2})|(?:the )?(first|second|third|fourth|fifth)(?: (?:one|book))?")
SAVE = re.compile(r"(?:确认(?:加入书架|关联|保存)?|confirm(?: link| add)?)(?:\s*[,，：:]?\s*(?:as\s+)?(在读|已读|想读|reading|finished|to read))?")
STATES = {**STATUS, "reading": "reading", "finished": "finished", "to read": "to_read"}
ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5}
READ = r"(?:reading|read|阅读|读书|看书|读)"
QUOTED = re.compile(READ + r"(?:\s+(?:the\s+)?book)?\s*[:：]?\s*(?:《([^《》]+)》|「([^「」]+)」|“([^“”]+)”|‘([^‘’]+)’|\"([^\"\n]+)\"|'([^'\n]+)')[。.!！]?", re.I)
LABELLED = re.compile(READ + r"\s*[:：]\s*([^\n;；。《》「」“”\"]{1,300})", re.I)
GENERIC = re.compile(r"(?:books?|reading|(?:a |an |my )?(?:english |technical |new )?books?|"
                     r"(?:a |an )?(?:article|paper|chapter)|(?:book )?chapter\s+\d+|(?:my |book )?notes|documentation|"
                     r"(?:read(?:ing)?(?: session| practice)?|\d+\s*(?:pages?|minutes?|mins?|hours?)|\d+\s*(?:分钟|页|小时))|"
                     r"阅读|读书|书籍|英语书|英文书|一本书|第[零一二三四五六七八九十\d]+章)", re.I)
PAGE, SCAN = 5, 64


def title_from(note):
    raw = (note or "").strip()
    match = QUOTED.fullmatch(raw) or LABELLED.fullmatch(raw)
    if not match:
        return None
    title = next(part.strip() for part in match.groups() if part)
    if "\n" in title or not 1 <= len(title) <= 300 or GENERIC.fullmatch(title) or not any(c.isalnum() for c in title):
        return None
    if match.re is LABELLED and (title.startswith(("'", "‘")) or title.endswith(("'", "’"))):
        return None
    return title


def original_link(row, en):
    href = (f"/tracker?day={row.day}#log-{row.source_id}" if row.source_type == "timelog" else
            f"/dashboard?day={row.day}#entry-{row.source_id}")
    return MessageLink(label=source_label(row, en).partition(" · ")[0], href=href)


def turn(draft, text, *, links=()):
    reply = MessageReply(status="clarify", message=text, links=list(links))
    reply._pending = draft
    return reply


async def menu(db, uid, draft):
    en = draft["en"]
    rows = await knowledge.reading_history_rows(db, uid, cutoff=datetime.fromisoformat(draft["cutoff"]),
                                                after=draft.get("after"), limit=SCAN + 1)
    lines, choices, links = [], [], []
    processed = 0
    for source in rows[:SCAN]:
        processed += 1
        title = title_from(source.note)
        if title:
            link = original_link(source, en)
            lines.append(f"{len(lines)+1}. 《{title}》 · {link.label}")
            links.append(link)
            choices.append([source.source_type, str(source.source_id), signature(source)])
            if len(choices) == PAGE:
                break
    more = len(rows) > processed
    if more:
        last = rows[processed - 1]
        draft["after"] = [last.start_time.isoformat(), last.source_type, str(last.source_id)]
        lines.append("Reply “next page” for older records." if en else "回复「下一页」可继续找更早的记录。")
    if not choices and not more:
        return MessageReply(status="answer", message="No more completed records with an explicit book title." if en
                            else "没有更多明确写出书名的已完成阅读记录。")
    draft.update(stage="source", choices=choices, more=more)
    intro = ("Choose a book and its original session by number, e.g. “pick 1”." if en
             else "按书名和原始时段选一条，例如回复「第一本」。")
    if not choices:
        intro = "No explicit title in this batch." if en else "这批记录没有明确书名。"
    return turn(draft, "\n".join([intro, *lines]), links=links)


async def matches_for(db, uid, title):
    return list(await db.scalars(select(KnowledgeNode).where(
        KnowledgeNode.user_id == uid, KnowledgeNode.kind == "book",
        func.lower(func.trim(KnowledgeNode.title)) == func.lower(title)).order_by(
            KnowledgeNode.archived, KnowledgeNode.id).limit(7)))


async def preview(db, uid, draft, source, books, chosen=None):
    en = draft["en"]
    link = original_link(source, en)
    heading = f"《{title_from(source.note)}》 · {link.label}\n"
    active = [b for b in books if not b.archived]
    if books and not active:
        return MessageReply(status="clarify", message=heading + ("This book is archived. Restore it before linking." if en
                            else "同名书已归档，请先核对并恢复需要关联的书。"), links=[node_link(b) for b in books])
    if len(active) > 1 and chosen is None:
        labels = []
        for i, book in enumerate(active, 1):
            parent = await knowledge.get_node(db, uid, book.parent_id) if book.parent_id else None
            location = parent.title if parent else ("Inbox" if en else "待整理")
            labels.append(f"{i}. {book.title} · {location}" + (f" · {book.author}" if book.author else ""))
        draft.update(stage="book", books=[[str(b.id), b.version] for b in active])
        return turn(draft, heading + ("Choose the matching shelf entry, e.g. “pick 1”.\n" if en else
                    "书架有同名书，请按分支或作者选择要关联的一本，例如「第一本」。\n") + "\n".join(labels),
                    links=[node_link(b) for b in active])
    book = chosen or (active[0] if active else None)
    draft.update(stage="confirm", book=[str(book.id), book.version] if book else None)
    if book:
        msg = ("Keep its existing shelf status and link this session? Reply “Confirm link”." if en
               else f"保留已有书籍的「{LABEL[book.book_status]}」状态，回复「确认关联」后关联这一次阅读。")
    elif draft.get("state"):
        msg = (f"Selected status: {draft['state'].replace('_', ' ')}. Reply “Confirm add”." if en else
               f"状态为「{LABEL[draft['state']]}」。回复「确认加入书架」。")
    else:
        msg = ("Choose a status and reply “Confirm as reading”, “Confirm as finished”, or “Confirm as to read”." if en else
               "请选择书的状态，回复「确认加入书架，在读」「确认加入书架，已读」或「确认加入书架，想读」。")
    return turn(draft, heading + msg, links=[link, *([node_link(book)] if book else [])])


async def respond(db, uid, text, command, pending):
    key = text.strip().rstrip("。.!！?？").casefold()
    token = str(command.client_message_id)
    if key in START:
        return await menu(db, uid, dict(flow="book_history", en=key.isascii(), origin=token, head=token,
                                         turn=token, cutoff=datetime.utcnow().isoformat()))
    if not pending or pending.get("flow") != "book_history" or text.endswith(("?", "？")):
        return None
    pick, save = PICK.fullmatch(key), SAVE.fullmatch(key)
    cancel = key in {"取消", "取消选取", "算了", "cancel"}
    more = key in {"下一页", "下一批", "next page"}
    if not (cancel or more or pick or save or key in STATES):
        return None
    en = pending["en"]
    root = await conversation_drafts.current_root(db, uid, pending)
    if not root:
        return MessageReply(status="clarify", message="This selection changed or closed. Open its latest reply." if en
                            else "此次选取已更新或结束，请查看最新回复。")
    draft = {**pending, "turn": token, "head": token}
    def finish(reply):
        conversation_drafts.advance(root, token, closed=reply._pending is None)
        return reply
    def restart():
        return finish(MessageReply(status="clarify", message="The source or shelf changed. Search again to check the current version."
                      if en else "原始记录或书架已变更，请重新从历史阅读记录找书，再核对来源和条目。"))
    if cancel:
        return finish(MessageReply(status="answer", message="Selection cancelled." if en else "已取消本次选取。"))
    if more and draft["stage"] == "source" and draft["more"]:
        return finish(await menu(db, uid, draft))
    index = None
    if pick:
        index = ORDINALS[pick[3]] if pick[3] else number(pick[1] or pick[2])
    if draft["stage"] == "source":
        if not index or index > len(draft["choices"]):
            return turn(pending, "Choose a source from this page." if en else "请先按编号选本页的一条阅读记录。")
        draft["selected"] = draft["choices"][index-1]
    typ, raw_id, original = draft["selected"]
    if command.context_source_id and (command.context_source_type, str(command.context_source_id)) != (typ, raw_id):
        return turn(pending, "Choose the same original session." if en else "当前选中的来源与这条阅读记录不同，请核对。")
    try:
        source = await knowledge.get_source(db, uid, typ, UUID(raw_id))
    except HTTPException as exc:
        if exc.status_code not in (404, 409):
            raise
        return restart()
    title = title_from(source.note)
    if await db.scalar(knowledge.shelved_sources(uid, typ).where(KnowledgeSource.source_id == source.source_id)):
        return finish(MessageReply(status="answer", message="This session is already linked to a book." if en
                      else "这个阅读时段已经关联书籍。"))
    if not title or signature(source) != original:
        return restart()
    books = await matches_for(db, uid, title)
    if draft["stage"] == "source":
        return finish(await preview(db, uid, draft, source, books))
    by_id = {str(b.id): b for b in books if not b.archived}
    if draft["stage"] == "book":
        if not index or index > len(draft["books"]):
            return turn(pending, "Choose the matching shelf entry by number." if en else "请按编号选要关联的书架条目。")
        selected = draft["books"][index-1]
        book = by_id.get(selected[0])
        if not book or book.version != selected[1]:
            return restart()
        return finish(await preview(db, uid, draft, source, books, chosen=book))
    selected = draft.get("book")
    book = by_id.get(selected[0]) if selected else None
    if (selected and (not book or book.version != selected[1])) or (not selected and books):
        return restart()
    if command.context_node_id and (not book or command.context_node_id != book.id):
        return turn(pending, "Choose the same shelf entry." if en else "当前打开的书架条目与所选书不同，请核对。")
    state = STATES.get(save[1] if save else key)
    if state:
        draft["state"] = state
    if (not save or (not book and (not draft.get("state") or key in {"确认关联", "confirm link"}))
            or (book and state)):
        return finish(await preview(db, uid, draft, source, books, chosen=book))
    if book:
        node = await knowledge.add_source(db, uid, book.id, typ, source.source_id, expected_version=book.version)
    else:
        node = await knowledge.put_node(db, uid, uuid4(), KnowledgeWrite(kind="book", title=title,
                      book_status=draft["state"], source_type=typ, source_id=source.source_id))
    msg = (f"Linked the original session to “{node.title}”." if en else f"已将这一次原始阅读关联到《{node.title}》。")
    return finish(MessageReply(status="saved", message=msg, links=[node_link(node), original_link(source, en)],
                  context_node_id=node.id, context_source_type=typ, context_source_id=source.source_id))
