"""Small, explicit knowledge commands shared by typed and dictated messages."""
import re
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select

from app.models.knowledge import KnowledgeNode, KnowledgeSource
from app.models.journal import DailyActivity
from app.models.time_log import TimeLog
from app.schemas.conversation import MessageLink, MessageReply
from app.schemas.knowledge import KnowledgeWrite
from app.services import conversation_drafts, knowledge


STATUS = {"想读": "to_read", "待读": "to_read", "在读": "reading", "正在读": "reading",
          "已读": "finished", "读完": "finished", "已读完": "finished"}
LABEL = {"to_read": "想读", "reading": "在读", "finished": "已读"}
UNLINK = {"解除这条来源关联", "解除来源关联", "取消这条来源关联", "移除这条来源关联", "unlink this source", "remove this source link"}
PARENT = r"(?:在(?P<parent>[^《》\n]{1,300}?)\s*(?:下面|下|中|里)\s*[,，]?\s*)?"
CREATE = r"(?:新建|建立|创建|添加|新增|加入|加|收录)"
NOTE = re.compile(r"(?:(?:给|在)(?:这本书|这个主题|这里)(?:下|中|里)?\s*)?"
                  r"(?:记(?:录)?(?:下|一条|一则|个)?|添加|写(?:下|一条|一则)?|提炼(?:一条)?)"
                  r"(?:读书|阅读|工作)?(?:心得|经验|笔记|收获|感悟)\s*[：:\s]\s*(.+)", re.S)
PERSONAL_NOTE = re.compile(r"我的(?:经验|心得|收获|感悟)(?:是[：:]?|[：:])\s*(.+)", re.S)
ENGLISH_NOTE = re.compile(r"(?:save|add|record|write)\s+(?:a |an )?(?:lesson|insight|note)\s*[:：]\s*(.+)", re.I | re.S)
AUTHOR = r"(?:\s*[,，；;]\s*作者(?:是|为|[：:])?\s*(?P<author>[^;\n；。]+))?"


def node_link(node):
    return MessageLink(label=node.title, href=f"/knowledge?node={node.id}")


def clarify(message, nodes=()):
    return MessageReply(status="clarify", message=message, links=[node_link(n) for n in nodes])


def unlink_request(text):
    return text.strip().rstrip("。.").casefold() in UNLINK


async def capture_context(db, user_id, command, recent, text, is_reflection):
    """A reply to a concrete record may cite it. A fresh note or search cannot."""
    capture = NOTE.fullmatch(text) or PERSONAL_NOTE.fullmatch(text) or ENGLISH_NOTE.fullmatch(text)
    if not capture and not is_reflection:
        return command
    ref = recent if command.reply_to_id is not None else None
    typ, source = command.context_source_type, command.context_source_id
    if source is None and ref and ref.context_source_id:
        typ, source = ref.context_source_type, ref.context_source_id
    node = command.context_node_id
    if not node and source:
        # A time block may be attached to several books. Keep its citation but
        # leave an ambiguous lesson in the inbox until a parent is chosen.
        book = await book_for_source(db, user_id, typ, source)
        node = book.id if book else None
    elif not node and ref and ref.context_node_id:
        candidate = await knowledge.get_node(db, user_id, ref.context_node_id)
        if candidate.kind in {"topic", "book"} and not candidate.archived:
            node = candidate.id
    return command.model_copy(update={"context_node_id": node, "context_source_type": typ, "context_source_id": source})


async def book_for_source(db, user_id, typ, source):
    books = await knowledge.list_nodes(db, user_id, kind="book", source_type=typ, source_id=source, limit=2, summary=True)
    return books[0] if len(books) == 1 else None


async def unlink(db, user_id, context, command, en=False):
    if not context or not command.context_source_id:
        return clarify("Select the item and the source link to remove." if en else "请选择要解除关联的知识条目和它引用的来源记录。")
    citation = await db.get(KnowledgeSource, (context.id, command.context_source_type, command.context_source_id))
    if not citation:
        message = "The selected item has no link to this source." if en else "这个条目没有关联这条来源。"
        return MessageReply(status="answer", message=message, links=[node_link(context)], context_node_id=context.id)
    node = await knowledge.remove_source(db, user_id, context.id, command.context_source_type,
                                         command.context_source_id, expected_version=context.version)
    message = f"Removed the source link from “{node.title}”." if en else f"已解除「{node.title}」与这条来源记录的关联。"
    return MessageReply(status="saved", message=message, links=[node_link(node)], context_node_id=node.id)


def visible_title(raw):
    value = raw.strip()
    for opening, closing in (("《", "》"), ("「", "」"), ("“", "”"), ('"', '"')):
        if value.startswith(opening) and value.endswith(closing):
            return value[1:-1].strip()
    return value


async def exact_nodes(db, user_id, title, kind, *, parent=None, filter_parent=False, author=None, active_only=True):
    # A book name may occur in several branches. Never take the first fuzzy hit.
    stmt = select(KnowledgeNode).where(
        KnowledgeNode.user_id == user_id, KnowledgeNode.kind == kind, KnowledgeNode.title == title,
    )
    if active_only:
        stmt = stmt.where(KnowledgeNode.archived.is_(False))
    if filter_parent:
        stmt = stmt.where(KnowledgeNode.parent_id == parent)
    if author is not None:
        stmt = stmt.where(KnowledgeNode.author == author)
    return (await db.scalars(stmt.order_by(KnowledgeNode.id).limit(6))).all()


async def resolve_parent(db, user_id, name, context):
    if not name or name.strip() in {"这里", "当前主题", "这个主题", "这本书", "当前书籍", "此处"}:
        if context is None and name:
            return None, clarify("请打开要使用的主题或书，再发送这条消息。")
        return context, None
    title = visible_title(name)
    if context and context.kind == "topic" and context.title == title:
        return context, None
    matches = await exact_nodes(db, user_id, title, "topic")
    if len(matches) == 1:
        return matches[0], None
    if matches:
        return None, clarify(f"有多个同名主题「{title}」。请打开目标主题，再发送这条消息。", matches)
    return None, clarify(f"找不到主题「{title}」。请核对名称或先建立这个主题。")


async def list_reply(db, user_id, *, kind=None, search=None):
    results = await knowledge.list_nodes(db, user_id, kind=kind, q=search, limit=13, summary=True)
    label = {"topic": "主题", "book": "书籍", "insight": "心得"}.get(kind, "结果")
    if not results:
        return MessageReply(status="answer", message=f"暂时没有匹配的{label}。")
    lines = [f"《{n.title}》 · {LABEL[n.book_status]}" if n.kind == "book" else n.title for n in results[:12]]
    links = [node_link(n) for n in results[:12]]
    if len(results) > 12:
        lines.append("还有更多条目，可到知识树查看。")
        links.append(MessageLink(label="打开知识树", href="/knowledge"))
    return MessageReply(status="answer", message="\n".join(lines), links=links)


def reading_source(model, typ, user_id, now):
    # Linking a work meeting to a book does not imply a reading session. Only
    # use a completed, explicitly reading-labelled source as reading evidence.
    note = func.lower(func.trim(model.note))
    reading = or_(note.in_(("read", "reading", "读书", "阅读", "看书")),
                  *(note.like(prefix) for prefix in ("reading: %", "reading %", "read %", "阅读《%", "读《%", "读书：%")))
    return select(KnowledgeSource.node_id).join(model, model.id == KnowledgeSource.source_id).where(
        KnowledgeSource.node_id == KnowledgeNode.id, KnowledgeSource.source_type == typ, reading,
        *knowledge.confirmed_source_conditions(model, user_id, now),
    ).exists()


async def reading_history(db, user_id, requested):
    now = datetime.utcnow()
    seen = or_(reading_source(TimeLog, "timelog", user_id, now), reading_source(DailyActivity, "activity", user_id, now))
    stmt = select(KnowledgeNode.id, KnowledgeNode.title, KnowledgeNode.book_status, KnowledgeNode.archived).where(
        KnowledgeNode.user_id == user_id, KnowledgeNode.kind == "book")
    if requested == "history":
        stmt = stmt.where(or_(KnowledgeNode.book_status.in_(("reading", "finished")), seen))
    else:
        stmt = stmt.where(KnowledgeNode.book_status == requested)
        if requested == "reading":
            stmt = stmt.where(KnowledgeNode.archived.is_(False))
    rows = (await db.execute(stmt.order_by(KnowledgeNode.updated_at.desc(), KnowledgeNode.id).limit(13))).all()
    if not rows:
        empty = {"history": "还没有已标为在读、读完或关联了实际阅读时段的书。",
                 "finished": "还没有书被标记为已读完。", "reading": "当前没有标记为在读的书。"}
        return MessageReply(status="answer", message=empty[requested], links=[MessageLink(label="打开书架", href="/knowledge?view=books")])
    labels = {"to_read": "有阅读记录，书架状态为想读", "reading": "在读", "finished": "已读完"}
    lines = [f"《{r.title}》 · {labels[r.book_status]}" + (" · 已归档" if r.archived else "") for r in rows[:12]]
    links = [node_link(r) for r in rows[:12]]
    if len(rows) > 12:
        lines.append("以上列出最近更新的 12 本。")
        suffix = "" if requested == "history" else "&book_status=" + requested
        links.append(MessageLink(label="打开书架", href="/knowledge?view=books" + suffix))
    return MessageReply(status="answer", message="\n".join(lines), links=links)


async def insight_history(db, user_id, book=None):
    stmt = select(KnowledgeNode.id, KnowledgeNode.title, func.substr(KnowledgeNode.body, 1, 120).label("excerpt"),
                  KnowledgeNode.archived).where(KnowledgeNode.user_id == user_id, KnowledgeNode.kind == "insight")
    if book:
        stmt = stmt.where(KnowledgeNode.parent_id == book.id)
    rows = (await db.execute(stmt.order_by(KnowledgeNode.updated_at.desc(), KnowledgeNode.id).limit(13))).all()
    if not rows:
        msg = f"《{book.title}》下面还没有保存的心得。" if book else "目前还没有保存的经验或心得。"
        return MessageReply(status="answer", message=msg, links=[node_link(book)] if book else [],
                            context_node_id=book.id if book else None)
    lines = []
    for row in rows[:12]:
        # Most short observations use their first sentence as the title.
        snippet = row.excerpt or ""
        description = snippet if snippet.startswith(row.title) else f"{row.title} · {snippet}" if snippet else row.title
        lines.append(description + ("（已归档）" if row.archived else ""))
    links = [node_link(row) for row in rows[:12]]
    if len(rows) > 12:
        lines.append("以上列出最近更新的 12 条心得。")
        links.append(node_link(book) if book else MessageLink(label="打开知识树", href="/knowledge"))
    return MessageReply(status="answer", message="\n".join(lines), links=links, context_node_id=book.id if book else None)


def book_question(command, message, flow, nodes=(), **values):
    reply = clarify(message, nodes)
    token = str(command.client_message_id)
    reply._pending = dict(flow=flow, origin=token, head=token, turn=token, closed=False,
                          link_type=command.context_source_type,
                          link_source=str(command.context_source_id) if command.context_source_id else None, **values)
    return reply


async def create(db, user_id, kind, title, body, parent, command, *, author=None, book_status=None, allow_namesake=False):
    if not title or len(title) > 300:
        return clarify("请提供 1–300 个字的名称。")
    if parent and (parent.archived or parent.kind == "insight" or (kind != "insight" and parent.kind != "topic")):
        return clarify("请选择一个主题作为上级。添加心得时也可以选择一本书。")
    parent_id = parent.id if parent else None
    if author and len(author) > 240:
        return clarify("作者姓名最多允许 240 个字。")
    if kind != "insight":
        scope = dict(parent=parent_id, filter_parent=bool(parent) or kind != "book")
        matches = await exact_nodes(db, user_id, title, kind, **scope)
        if author and matches:
            precise = await exact_nodes(db, user_id, title, kind, author=author, **scope)
            if not precise and not allow_namesake:
                return book_question(command, f"书架已有同名书，作者与「{author}」未能匹配。若是另一本，回复「另建同名书」；"
                                     "若要修改已有作者，请打开那本书再说「把这本书的作者改为……」。",
                                     "book_namesake", matches, title=title, author=author, book_status=book_status,
                                     parent=str(parent_id) if parent_id else None)
            matches = precise
        if len(matches) > 1:
            return clarify("已有多个同名条目。请打开你要查看或补充的那一项。", matches)
        if matches:
            n = matches[0]
            if command.context_source_id:
                n = await knowledge.add_source(db, user_id, n.id, command.context_source_type, command.context_source_id)
                return MessageReply(status="saved", message=f"「{title}」已有条目，来源已关联。",
                                    links=[node_link(n)], context_node_id=n.id)
            return MessageReply(status="answer", message=f"这个位置已有「{title}」。",
                                links=[node_link(n)], context_node_id=n.id)
    values = dict(kind=kind, title=title, parent_id=parent_id)
    if author:
        values["author"] = author
    if book_status:
        values["book_status"] = book_status
    if body:
        values["body"] = body
    if command.context_source_id:
        values.update(source_type=command.context_source_type, source_id=command.context_source_id)
    n = await knowledge.put_node(db, user_id, uuid4(), KnowledgeWrite(**values))
    name = {"topic": "主题", "book": "书籍", "insight": "心得"}[kind]
    where = (f" · {author}" if author else "") + (f" · {parent.title}" if parent else "")
    if book_status:
        where += f" · {LABEL[book_status]}"
    source = "，已关联原始时间记录" if command.context_source_id else ""
    return MessageReply(status="saved", message=f"已保存{name}「{n.title}」{where}{source}。",
                        links=[node_link(n)], context_node_id=n.id, context_source_type=command.context_source_type,
                        context_source_id=command.context_source_id)


async def book_reply(db, user_id, title, context, status, *, command=None, stated=False, author=None,
                     new_author=None, show_author=False):
    title = visible_title(title) if title else None
    if context and context.kind == "book" and (not title or context.title == title) and (not author or context.author == author):
        book = context
    elif title:
        matches = await exact_nodes(db, user_id, title, "book",
                                    parent=context.id if context else None,
                                    filter_parent=context is not None and context.kind == "topic", author=author)
        if not matches and context and context.kind == "topic":
            matches = await exact_nodes(db, user_id, title, "book", author=author)
        if len(matches) != 1:
            if matches:
                if command:
                    lines = []
                    for i, n in enumerate(matches, 1):
                        parent = await knowledge.get_node(db, user_id, n.parent_id) if n.parent_id else None
                        lines.append(f"{i}. {n.author or '作者未记录'} · {parent.title if parent else '待整理'}")
                    options = "\n".join(lines)
                    return book_question(command, f"有多本《{title}》。请说「作者是……」或「选第 1 本」。\n{options}",
                                         "book_choice", matches, choices=[[str(n.id), n.version] for n in matches],
                                         status=status, new_author=new_author, show_author=show_author)
                return clarify(f"有多本《{title}》。请打开要操作的书，再发一次。", matches)
            if command and stated:
                parent = str(context.id) if context and context.kind == "topic" else None
                return book_question(command, f"书架里还没有《{title}》。要加入并标为{LABEL[status]}吗？回复「确认加入书架」。",
                                     "book_add_status", title=title, parent=parent, author=author, book_status=status)
            return clarify(f"没有找到《{title}》，请核对书名。")
        book = matches[0]
    else:
        return clarify("请打开一本书或告诉我完整书名。")
    if show_author:
        label = book.author or "尚未记录"
        return MessageReply(status="answer", message=f"《{book.title}》的作者：{label}。",
                            links=[node_link(book)], context_node_id=book.id)
    if new_author:
        if len(new_author) > 240:
            return clarify("作者姓名最多允许 240 个字。")
        if book.author == new_author:
            return MessageReply(status="answer", message=f"《{book.title}》的作者已是{new_author}。", links=[node_link(book)], context_node_id=book.id)
        n = await knowledge.put_node(db, user_id, book.id, KnowledgeWrite(expected_version=book.version, author=new_author))
        return MessageReply(status="saved", message=f"《{n.title}》的作者已设为{new_author}。", links=[node_link(n)], context_node_id=n.id)
    if not status or book.book_status == status:
        return MessageReply(status="answer", message=f"《{book.title}》的状态是{LABEL[book.book_status]}。",
                            links=[node_link(book)], context_node_id=book.id)
    n = await knowledge.put_node(db, user_id, book.id, KnowledgeWrite(expected_version=book.version, book_status=status))
    return MessageReply(status="saved", message=f"《{n.title}》已标为{LABEL[n.book_status]}。",
                        links=[node_link(n)], context_node_id=n.id)


async def book_followup(db, user_id, text, command, pending):
    key = text.rstrip("。").strip()
    flow = pending["flow"]
    cancel = key in {"取消", "不用了", "算了", "取消草稿"}
    author = re.fullmatch(r"作者(?:是|为|[：:])\s*(.+)", key)
    number = re.fullmatch(r"(?:选择|选)?第\s*(\d{1,2})\s*本", key)
    confirm = (flow == "book_add_status" and key in {"确认加入书架", "加入书架", "确认添加", "是的，加入书架"}
               or flow == "book_namesake" and key in {"另建同名书", "另建一本", "这是另一本"}
               or flow == "book_choice" and (author or number))
    if not confirm and not cancel:
        return None
    root = await conversation_drafts.current_root(db, user_id, pending)
    if not root:
        return clarify("这条书目确认已更新或结束，请打开当前书籍。")
    if cancel:
        conversation_drafts.advance(root, str(command.client_message_id), closed=True)
        return MessageReply(status="answer", message="已取消这次书目修改。")
    if flow == "book_choice":
        books = [await knowledge.get_node(db, user_id, UUID(id)) for id, _ in pending["choices"]]
        if number:
            i = int(number[1]) - 1
            selected = books[i] if 0 <= i < len(books) else None
        else:
            matching = [b for b in books if b.author == visible_title(author[1])]
            selected = matching[0] if len(matching) == 1 else None
        if not selected:
            ask = clarify("没有唯一匹配，请用上一条列出的书籍序号选择。", books)
            ask._pending = {**pending, "turn": str(command.client_message_id)}
            conversation_drafts.advance(root, str(command.client_message_id))
            return ask
        if selected.archived or selected.version != dict(pending["choices"])[str(selected.id)]:
            return clarify("这本书已经更新，请先打开当前书目再修改。", [selected])
        reply = await book_reply(db, user_id, selected.title, selected, pending["status"],
                                 new_author=pending["new_author"], show_author=pending.get("show_author", False))
    else:
        parent = await knowledge.get_node(db, user_id, UUID(pending["parent"])) if pending.get("parent") else None
        if pending["link_source"]:
            command = command.model_copy(update={"context_source_type": pending["link_type"],
                                                  "context_source_id": UUID(pending["link_source"])})
        reply = await create(db, user_id, "book", pending["title"], None, parent, command, author=pending.get("author"),
                             book_status=pending.get("book_status"), allow_namesake=flow == "book_namesake")
        if reply.status == "answer" and reply.context_node_id and pending.get("book_status"):
            current = await knowledge.get_node(db, user_id, reply.context_node_id)
            reply = await book_reply(db, user_id, current.title, current, pending["book_status"])
    conversation_drafts.advance(root, str(command.client_message_id), closed=True)
    return reply


async def describe(db, user_id, node):
    lines = [node.title]
    if node.kind == "book":
        lines.append(f"阅读状态：{LABEL[node.book_status]}" + (f" · {node.author}" if node.author else ""))
    if node.body:
        lines.append(node.body[:1600] + ("…" if len(node.body) > 1600 else ""))
    links = [node_link(node)]
    if node.kind != "insight":
        children = await knowledge.list_nodes(db, user_id, parent_id=node.id, limit=11)
        if children:
            lines.append("分支下有 " + "、".join(n.title for n in children[:10]) + (" 等条目。" if len(children) > 10 else "。"))
            links.extend(node_link(n) for n in children[:10])
    return MessageReply(status="answer", message="\n".join(lines), links=links, context_node_id=node.id)


REFERENCE = r"(?:这本书|这个主题|这个分支|这条心得|这个条目|当前条目)"


async def selected_command(db, user_id, text, context):
    named = re.fullmatch(r"(?:查看|打开)\s*(主题|书籍?|心得)\s*[「《]([^」》]+)[」》][。？?]?", text)
    if named:
        kind = {"主题": "topic", "书": "book", "书籍": "book", "心得": "insight"}[named[1]]
        rows = await exact_nodes(db, user_id, named[2], kind)
        if len(rows) != 1:
            return clarify("请核对完整名称并选择一个条目。", rows)
        return await describe(db, user_id, rows[0])
    show = re.fullmatch(r"(?:查看|打开)" + REFERENCE + r"(?:的(?:内容|笔记|正文|分支))?[。？?]?", text)
    state = re.fullmatch(r"(归档|恢复)" + REFERENCE + r"[。]?", text)
    rename = re.fullmatch(r"(?:把|将)" + REFERENCE + r"(?:改名为|重命名为)\s*(.+?)[。]?", text)
    edit = re.fullmatch(r"(?:把|将)" + REFERENCE + r"(?:的)?正文(?:更新为|改为)\s*[：:]?\s*(.+)", text, re.S)
    move = re.fullmatch(r"(?:把|将)" + REFERENCE + r"(?:移动到|移到|移入)\s*(?P<kind>主题|书籍?)?"
                        r"(?:(?:《(?P<book>[^《》]+)》)|(?:「(?P<name>[^「」]+)」))(?:下)?[。]?", text)
    if not any((show, state, rename, edit, move)):
        return None
    if not context:
        return clarify("请先打开要操作的知识条目。")
    if show:
        return await describe(db, user_id, context)
    if text.endswith(("?", "？")) and not edit:
        return clarify("请用明确指令说明要修改哪个条目。")
    values = {}
    if state:
        values["archived"] = state[1] == "归档"
        result = "已归档" if values["archived"] else "已恢复"
        if values["archived"] == context.archived:
            return MessageReply(status="answer", message=f"「{context.title}」{result}。", links=[node_link(context)])
    elif rename:
        name = visible_title(rename[1])
        if not name or len(name) > 300:
            return clarify("名称需要 1–300 个字。")
        values["title"], result = name, "已更名"
    elif edit:
        values["body"], result = edit[1].strip(), "已更新正文"
    else:
        name = move["book"] or move["name"]
        if move["book"] or move["kind"] in {"书", "书籍"}:
            kinds = ("book",)
        elif move["kind"] == "主题" or context.kind != "insight":
            kinds = ("topic",)
        else:
            kinds = ("topic", "book")
        matches = []
        for kind in kinds:
            matches.extend(await exact_nodes(db, user_id, name, kind))
        if not matches:
            return clarify(f"没有匹配的目标「{name}」，请核对书名或主题名。")
        if len(matches) > 1:
            lines = [f"有多个目标「{name}」。回复「移到第 1 项」这样的序号即可选择。"]
            for i, n in enumerate(matches, 1):
                parent = await knowledge.get_node(db, user_id, n.parent_id) if n.parent_id else None
                lines.append(f"{i}. {parent.title + ' / ' if parent else ''}{n.title}（{'书' if n.kind == 'book' else '主题'}）")
            choice = clarify("\n".join(lines), matches)
            choice._pending = dict(flow="move", original=str(context.id), version=context.version,
                                   candidates=[str(n.id) for n in matches])
            return choice
        parent = matches[0]
        values["parent_id"], result = parent.id, f"已移到「{parent.title}」下"
    node = await knowledge.put_node(db, user_id, context.id, KnowledgeWrite(expected_version=context.version, **values))
    return MessageReply(status="saved", message=f"「{node.title}」{result}。", links=[node_link(node)], context_node_id=node.id)


async def respond(db, user_id, text, command, context, pending=None):
    key = re.sub(r"\s+", "", text).rstrip("。？！?")
    if pending and pending.get("flow") in {"book_choice", "book_add_status", "book_namesake"}:
        next_book = await book_followup(db, user_id, text, command, pending)
        if next_book is not None:
            return next_book
    if pending and pending.get("flow") == "move":
        m = re.fullmatch(r"(?:移到|选择)第\s*(\d{1,2})\s*项[。]?", text)
        if m:
            index = int(m[1]) - 1
            if not 0 <= index < len(pending["candidates"]):
                retry = clarify("请选择上一条消息中列出的目标序号。")
                retry._pending = pending
                return retry
            if command.context_node_id and str(command.context_node_id) != pending["original"]:
                return clarify("当前选中条目与之前要移动的条目不同，请重新选择。")
            parent = await knowledge.get_node(db, user_id, UUID(pending["candidates"][index]))
            node = await knowledge.put_node(db, user_id, UUID(pending["original"]), KnowledgeWrite(
                expected_version=pending["version"], parent_id=parent.id))
            return MessageReply(status="saved", message=f"「{node.title}」已移到「{parent.title}」下。",
                                links=[node_link(node)], context_node_id=node.id)
    if unlink_request(text):
        return await unlink(db, user_id, context, command)
    if key in {"关联这本书与这条记录", "把这条记录关联到这本书", "将这条记录关联到这本书"} and not text.endswith(("？", "?")):
        if not context or context.kind != "book" or not command.context_source_id:
            return clarify("请选择书架上的书以及要关联的已完成记录，再发送这条消息。")
        linked = await knowledge.add_source(db, user_id, context.id, command.context_source_type, command.context_source_id)
        return MessageReply(status="saved", message=f"《{linked.title}》已关联这条来源记录。",
                            links=[node_link(linked)], context_node_id=linked.id)
    list_commands = {"查看主题": "topic", "列出主题": "topic", "有哪些主题": "topic", "我的主题": "topic",
                     "查看书架": "book", "我的书架": "book", "查看书单": "book", "列出书籍": "book",
                     "查看阅读": "book", "查看心得": "insight", "列出经验": "insight"}
    reading_queries = {"我看了哪些书": "history", "我读过哪些书": "history", "我读完了哪些书": "finished",
                       "我读完哪些书了": "finished", "我正在读哪些书": "reading", "我在读哪些书": "reading"}
    if key in reading_queries:
        return await reading_history(db, user_id, reading_queries[key])
    if key in {"我积累了哪些经验", "我有哪些心得", "我记录了哪些心得"}:
        return await insight_history(db, user_id)
    related = re.fullmatch(r"(?:《(?P<title>[^《》\n]+)》|这本书)(?:下面|下|中|里)?(?:有(?:什么|哪些)|的)(?:阅读|读书)?(?:心得|经验|笔记)[。？?]?", text)
    if related:
        name = related["title"]
        if context and context.kind == "book" and (not name or name == context.title):
            return await insight_history(db, user_id, context)
        books = await exact_nodes(db, user_id, name, "book", active_only=False) if name else []
        if len(books) == 1:
            return await insight_history(db, user_id, books[0])
        return clarify("请核对书名并打开要查看的那本书，再问「这本书下面有什么心得」。", books)
    if key in list_commands:
        return await list_reply(db, user_id, kind=list_commands[key])
    selected = await selected_command(db, user_id, text, context)
    if selected is not None:
        return selected
    m = re.fullmatch(r"(?:搜索知识|查找知识|搜索书籍|搜索主题)\s*[：: ]\s*(.+)", text)
    if m:
        kind = "book" if text.startswith("搜索书籍") else "topic" if text.startswith("搜索主题") else None
        return await list_reply(db, user_id, kind=kind, search=m[1].strip())

    # Preserve the literal body, including punctuation and newlines.
    m = NOTE.fullmatch(text)
    if m:
        body = m[1].strip()
        if not body:
            return clarify("想留下哪一句心得？")
        title = body.splitlines()[0][:80].strip()
        return await create(db, user_id, "insight", title, body, context, command)
    m = PERSONAL_NOTE.fullmatch(text)
    if m:
        body = m[1].lstrip("：: ").strip()
        if body:
            return await create(db, user_id, "insight", body.splitlines()[0][:80], body, context, command)
        return clarify("想留下哪一句心得？")
    if key in {"记一条经验", "记一条心得", "提炼心得", "记录心得", "提炼经验", "记笔记"}:
        return clarify("请写下想保留的内容，例如「记一条经验：评审前先列出输入和输出」。")

    # Commands in questions or multiple instructions require clarification.
    if text.endswith(("？", "?")):
        status_command = None
    else:
        status_command = re.fullmatch(
            r"(?:把|将)?\s*(?:《(?P<title>[^《》\n]+)》|这本书)\s*"
            r"(?:标(?:记)?为|改为|设为|标记成)\s*(?P<status>在读|想读|待读|正在读|已读完|已读|读完)[。]?", text)
    if status_command:
        return await book_reply(db, user_id, status_command["title"], context, STATUS[status_command["status"]], command=command)
    who = re.fullmatch(r"(?:查看|查询)?(?:《(?P<title>[^《》\n]+)》|这本书)(?:的)?作者"
                       r"(?:是谁|叫什么|是什么|信息)?[？?。]?", text)
    if who:
        return await book_reply(db, user_id, who["title"], context, None, command=command, show_author=True)
    if not text.endswith(("？", "?")):
        stated = re.fullmatch(r"我(?:最近)?(?:正在读|在读|开始读|读完了|已经读完了?)\s*《(?P<title>[^《》\n]+)》" + AUTHOR + r"[。]?", text)
        if stated:
            status = "finished" if "读完" in text[:text.index("《")] else "reading"
            return await book_reply(db, user_id, stated["title"], context, status, command=command, stated=True,
                                    author=stated["author"].strip() if stated["author"] else None)
        author_edit = re.fullmatch(r"(?:把|将)?(?:《(?P<title>[^《》\n]+)》|这本书)(?:的)?作者"
                                   r"(?:改为|改成|更正为|设为)\s*(?P<author>.+?)[。]?", text)
        if author_edit:
            value = visible_title(author_edit["author"])
            if value in {"未知", "不知道", "不详", "不确定"}:
                return clarify("作者尚不确定时可以留空。请在核实后再更新。")
            return await book_reply(db, user_id, author_edit["title"], context, None, command=command, new_author=value)
    m = re.fullmatch(r"(?:查看|查询)?\s*(?:《(?P<title>[^《》\n]+)》|这本书)\s*"
                     r"(?:的)?(?:阅读)?状态(?:是什么|如何)?[。？?]?", text)
    if m:
        return await book_reply(db, user_id, m["title"], context, None)

    if text.endswith(("？", "?")) or "\n" in text:
        return None
    topic = re.fullmatch(PARENT + CREATE + r"(?:一个)?主题\s*[：:]?\s*(?P<title>.+?)[。]?", text)
    book = (re.fullmatch(PARENT + CREATE + r"(?:一本|一部|本)?\s*(?:书籍|书目|书)?\s*[：:]?\s*《(?P<title>[^《》]+)》" + AUTHOR + r"[。]?", text)
            or re.fullmatch(PARENT + r"(?:把|将)\s*《(?P<title>[^《》]+)》\s*(?:加入|添加到|放入)(?:我的)?书架" + AUTHOR + r"[。]?", text))
    match = topic or book
    if match:
        if re.search(r"[，,；;](?:\s*(?:然后|并|再|以及|同时)?\s*)" + CREATE, match["title"]):
            return clarify("请把每个要新增的条目分别发送，一条消息写一个名称。")
        implicit = context if not book or context is None or context.kind == "topic" else None
        parent, error = await resolve_parent(db, user_id, match["parent"], implicit)
        if error:
            return error
        author = visible_title(book["author"]) if book and book["author"] else None
        return await create(db, user_id, "topic" if topic else "book",
                            visible_title(match["title"]), None, parent, command,
                            author=None if author in {"未知", "不详", "不知道", "不确定"} else author)
    return None
