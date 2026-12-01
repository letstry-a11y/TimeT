"""Find personal lessons by their own words or the topic/book where they were filed."""
import re
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, case, func, literal, or_, select, union_all
from sqlalchemy.orm import aliased

from app.models.journal import DailyActivity
from app.models.knowledge import KnowledgeNode as Node, KnowledgeSource as Citation
from app.models.time_log import TimeLog
from app.schemas.conversation import MessageLink, MessageReply
from app.services import conversation_clock, journal, knowledge
from app.services.conversation_book_history import ORDINALS, PICK
from app.services.conversation_knowledge import node_link, visible_title
from app.services.conversation_time import local_clock, record_link


PAGE = 5
BOOK_TITLE = r"《[^《》\n]{1,300}》"
# These direct book requests belong to conversation_knowledge.insight_history,
# which also returns the book context and its archived notes.
BOOK_HISTORY = re.compile(BOOK_TITLE + r"(?:下面|下|中|里)?(?:有(?:什么|哪些)|的)(?:阅读|读书)?(?:心得|经验|笔记)[。？?]?")
QUOTED = (rf"(?:{BOOK_TITLE}" r"|「[^「」\n]{1,300}」|『[^『』\n]{1,300}』|“[^“”\n]{1,300}”"
          r"""|"[^"\n]{1,300}"|‘[^‘’\n]{1,300}’|'[^'\n]{1,300}')""")
NAMED_BRANCH = rf"(主题|书籍?)\s*({QUOTED})"
BRANCH = rf"(?:{NAMED_BRANCH}|{BOOK_TITLE})"
LOCATION = r"(?:下面|里面|下|里|中|的)"
TERM = rf"(?P<term>{BRANCH}{LOCATION}?|[^。！？?!；;，,\n]{{1,300}}?)"
LESSONS = r"(?P<archived>已归档的?)?(?:心得|经验|教训|笔记|收获)"
ASK = r"(?:我)?(?:过去|以前|之前|以往)?(?:我)?(?:都)?(?:有|积累了|保存了|写过|留下了)?(?:哪些|什么)" + LESSONS
END = r"(?:(?:可以|可供|可|能|值得)(?:参考|借鉴)(?:一下)?)?(?:吗|呢)?"
CHINESE = [
    re.compile(r"(?:我)?(?:现在|今天|接下来)?(?:需要|要|准备|打算|正在)(?:做|进行|参加|开展|写)?\s*" + TERM + r"[，,；;。\s]*" + ASK + END),
    re.compile(r"(?:我)?(?:过去|以前|之前|以往)?(?:关于|有关|针对|围绕)\s*" + TERM + r"(?:方面|相关|的)?[，,\s]*" + ASK + END),
    re.compile(r"(?:查一下|查看|找找|找一下|查找)(?:我)?(?:过去|以前|之前)?(?:关于|有关)\s*" + TERM + r"(?:方面)?的" + LESSONS),
    re.compile(rf"(?P<term>{BRANCH}){LOCATION}?[，,\s]*" + ASK + END),
]
EN_LESSONS = r"(?P<archived>archived\s+)?(?:lessons|insights|notes)"
ENGLISH = [
    re.compile(r"(?:please\s+)?what (?:did i learn|have i learn(?:ed|t)) (?:about|from) (?P<term>.{1,300})", re.I),
    re.compile(r"(?:what|which) (?:past |saved |previous )?" + EN_LESSONS + r" (?:do i have|did i (?:save|learn)|can i (?:use|refer to)) (?:about|on|for|from) (?P<term>.{1,300})", re.I),
    re.compile(r"(?:show|find) (?:me )?my (?:saved |past )?" + EN_LESSONS + r" (?:about|on|from) (?P<term>.{1,300})", re.I),
    re.compile(r"i(?: am|['’]m) (?:preparing for|working on) (?:an? )?(?P<term>[^,;.?!\n]{1,300}?)(?:[,;.]\s*|\s+)"
               r"(?:what|which) (?:past |saved )?" + EN_LESSONS + r" (?:can i (?:use|refer to)|do i have)", re.I),
]


def search_term(raw):
    named = re.fullmatch(rf"{NAMED_BRANCH}{LOCATION}?", raw)
    if named:
        return named[2][1:-1].strip(), "topic" if named[1] == "主题" else "book"
    book = re.fullmatch(rf"({BOOK_TITLE}){LOCATION}?", raw)
    if book:
        return visible_title(book[1]), "book"
    english = re.fullmatch(r"(?:the |my )?(topic|book)\s+(.+)", raw, re.I)
    if english:
        title = english[2].strip()
        return (title[1:-1].strip() if re.fullmatch(QUOTED, title) else title), english[1].lower()
    return visible_title(raw), None


def parse(text):
    if BOOK_HISTORY.fullmatch(text.strip()):
        return None
    phrase = text.strip().rstrip("。！？?!. ").strip()
    include = re.search(r"[（(,， ]*(?:包括已归档|包括归档|含已归档|含归档|including archived(?: items| lessons)?)[）)]?$", phrase, re.I)
    if include:
        phrase = phrase[:include.start()].strip()
    for en, patterns in ((False, CHINESE), (True, ENGLISH)):
        for pattern in patterns:
            match = pattern.fullmatch(phrase)
            if match:
                term, scope = search_term(match["term"].strip())
                if term and any(c.isalnum() for c in term):
                    archive = "archived" if match.groupdict().get("archived") else "active"
                    if include:
                        archive = "all"
                    return dict(term=term, scope=scope, archive=archive, en=en)
    return None


def terms(term):
    phrase = term.lower()
    forms = [phrase]
    if re.search(r"\b[a-z]{2,}ies$", phrase):
        forms.append(phrase[:-3] + "y")
    elif re.search(r"\b[a-z]{3,}(?<![siu])s$", phrase):
        forms.append(phrase[:-1])
    return forms


def matches(column, term):
    # Match literal phrases, including SQL wildcard characters.
    return or_(*(func.lower(column).contains(form, autoescape=True) for form in terms(term)))


def branch_ids(uid, root_filter, archive):
    # UNION of IDs terminates even for a legacy cycle. Every hop rechecks ownership.
    visible = [Node.kind.in_(("topic", "book"))]
    if archive == "active":
        visible.append(Node.archived.is_(False))
    branch = select(Node.id, Node.user_id).where(Node.user_id == uid, *visible, root_filter).cte("recall_branch", recursive=True)
    # Carry the owner alongside the parent, as branch export does, to avoid scanning the owner's whole library at every level.
    return branch.union(select(Node.id, Node.user_id).where(Node.user_id == branch.c.user_id,
                                                            Node.parent_id == branch.c.id, *visible))


async def originals(db, uid, ids):
    if not ids:
        return {}
    # One current, verified citation per result. A deleted or cancelled citation cannot hide a later valid one.
    rows = []
    now = datetime.utcnow()
    for typ, model in (("timelog", TimeLog), ("activity", DailyActivity)):
        rows.append(select(Citation.node_id, literal(typ).label("typ"), model.id, model.start_time,
                           Citation.created_at).join_from(Citation, model, Citation.source_id == model.id).where(
            Citation.node_id.in_(ids), Citation.source_type == typ, *knowledge.confirmed_source_conditions(model, uid, now)))
    evidence = union_all(*rows).subquery()
    rank = func.row_number().over(partition_by=evidence.c.node_id,
                                  order_by=(evidence.c.created_at, evidence.c.typ, evidence.c.id))
    ranked = select(evidence, rank.label("position"), literal(None).label("note")).subquery()
    found = await db.execute(select(ranked).where(ranked.c.position == 1))
    return {row.node_id: row for row in found}


def excerpt(body, term, width=130):
    text = (body or "").strip()
    lower = text.lower()
    match = min((lower.index(form) for form in terms(term) if form in lower), default=-1)
    start = max(0, match - 32) if match >= 0 and match + len(term) > width else 0
    return ("…" if start else "") + text[start:start + width] + ("…" if start + width < len(text) else "")


CHOICE_SIZE = 6
NEXT = {"下一页", "更多", "next page", "show more"}


async def branch_choices(db, uid, query, *, selected=None, after=None):
    """Return the matching branch ID or a menu. Even a one-item last page requires a choice."""
    term, scope, archive, en = (query[k] for k in ("term", "scope", "archive", "en"))
    parent = aliased(Node)
    exact = (select(Node.id, Node.created_at, Node.title, Node.author, parent.title.label("parent"))
             .outerjoin(parent, and_(Node.parent_id == parent.id, parent.user_id == uid))
             .where(Node.user_id == uid, Node.kind == scope, func.lower(Node.title) == term.lower()))
    if archive == "active":
        exact = exact.where(Node.archived.is_(False))
    if selected:
        exact = exact.where(Node.id == UUID(selected))
    if after:
        stamp, item_id = datetime.fromisoformat(after[0]), UUID(after[1])
        exact = exact.where(or_(Node.created_at > stamp, and_(Node.created_at == stamp, Node.id > item_id)))
    rows = (await db.execute(exact.order_by(Node.created_at, Node.id).limit(CHOICE_SIZE + 1))).all()
    if not rows:
        if after:
            return None, None
        return None, MessageReply(status="answer", message=(f'No matching branch named “{term}” was found.' if en else f"没有找到名为「{term}」的匹配分支。"))
    if len(rows) == 1 and not after:
        return rows[0].id, None
    page = rows[:CHOICE_SIZE]
    more = len(rows) > len(page)
    message = (f"Choose a branch by its number on this page (1–{len(page)})." if en
               else f"有多个同名条目，请回复本页序号（1–{len(page)}）或打开对应分支。")
    if more:
        message += (' Say “next page” to see more.' if en else "回复「下一页」可查看其余分支。")
    links = [MessageLink(label=" · ".join(filter(None, (f"{i}. {n.title}", n.author, n.parent))), href=node_link(n).href)
             for i, n in enumerate(page, 1)]
    reply = MessageReply(status="clarify", message=message, links=links)
    reply._pending = dict(flow="recall_choice", query=query, choices=[str(n.id) for n in page], more=more,
                          after=[page[-1].created_at.isoformat(), str(page[-1].id)])
    return None, reply


async def answer(db, uid, query, *, after=None, shown=0, selected=None):
    term, scope, archive, en = (query[k] for k in ("term", "scope", "archive", "en"))
    container = matches(Node.title, term)
    if scope:
        branch_id, reply = await branch_choices(db, uid, query, selected=selected)
        if reply:
            return reply
        selected = str(branch_id)
        container = Node.id == branch_id
    branch = branch_ids(uid, container, archive)
    inherited = Node.parent_id.in_(select(branch.c.id))
    in_title, in_body = matches(Node.title, term), matches(Node.body, term)
    rank = case((in_title, 0), (in_body, 1), else_=2)
    parent = aliased(Node)
    stmt = (select(Node.id, Node.created_at, rank.label("relevance"), Node.title, Node.body, Node.archived, parent.title.label("parent"))
            .outerjoin(parent, and_(Node.parent_id == parent.id, parent.user_id == uid))
            .where(Node.user_id == uid, Node.kind == "insight", inherited if scope else or_(in_title, in_body, inherited)))
    if archive != "all":
        stmt = stmt.where(Node.archived.is_(archive == "archived"))
    if after:
        last_rank, stamp, item_id = after[0], datetime.fromisoformat(after[1]), UUID(after[2])
        stmt = stmt.where(or_(rank > last_rank, and_(rank == last_rank, Node.created_at < stamp),
                              and_(rank == last_rank, Node.created_at == stamp, Node.id > item_id)))
    found = (await db.execute(stmt.order_by(rank, Node.created_at.desc(), Node.id).limit(PAGE + 1))).all()
    if not found:
        if after:
            message = "No more matching lessons." if en else "没有更多匹配的心得了。"
        elif scope:
            message = f'No matching lessons in “{term}” for this search.' if en else f"「{term}」下面暂时没有符合当前范围的心得。"
        else:
            message = (f'No saved lessons matched “{term}”. Try another phrase from a note, book or topic.'
                       if en else f"没有找到与「{term}」匹配的已存心得。可以换一个写过的关键词、书名或主题名。")
        links = [MessageLink(label=term, href=f"/knowledge?node={selected}")] if selected else []
        return MessageReply(status="answer", message=message, links=links, context_node_id=UUID(selected) if selected else None)
    page = found[:PAGE]
    sources = await originals(db, uid, [n.id for n in page])
    lines = [f'Your saved lessons on “{term}”' if en else f"你保存的「{term}」相关心得"]
    links = []
    for i, node in enumerate(page, shown + 1):
        title = node.title + ((" (archived)" if en else "（已归档）") if node.archived else "")
        quoted = excerpt(node.body, term)
        label = f"{i}. {title}" + (f" · {node.parent}" if node.parent else "")
        lines.append(label + (f" — {quoted}" if quoted and quoted != node.title else ""))
        links.append(MessageLink(label=f"{i}. {title}", href=node_link(node).href))
        if source := sources.get(node.id):
            day = journal.local_day(source.start_time)
            links.append(MessageLink(label=f"{i} · " + ("Source" if en else "原始记录") + f" · {day} {local_clock(source.start_time)}",
                                     href=record_link(source, source.typ, en).href))
    if len(found) > PAGE:
        lines.append('Say “next page” for more.' if en else "回复「下一页」可继续查看。")
    reply = MessageReply(status="answer", message="\n".join(lines), links=links)
    if len(found) > PAGE:
        last = page[-1]
        reply._pending = dict(flow="recall_page", query=query, selected=selected, shown=shown + len(page),
                              after=[last.relevance, last.created_at.isoformat(), str(last.id)])
    return reply


async def respond(db, uid, text, pending, context=None):
    key = text.strip().rstrip("。.!！?？").casefold()
    if pending and key in NEXT and pending.get("flow") in {"recall_page", "recall_choice"}:
        query, after = pending["query"], pending.get("after")
        if not after:
            # Older receipts had only an offset; it cannot reliably identify a result after edits.
            return MessageReply(status="clarify", message="Please repeat the search to use the updated results." if query["en"]
                                else "请重新发送原问题，查看更新后的结果。")
        if pending["flow"] == "recall_page":
            return await answer(db, uid, query, after=after, shown=pending["shown"], selected=pending["selected"])
        if pending["more"]:
            _, reply = await branch_choices(db, uid, query, after=after)
            if reply:
                return reply
        reply = MessageReply(status="clarify", message="This was the last page. Choose a number from it." if query["en"]
                             else "已经是最后一页，请回复本页内的序号。")
        reply._pending = {**pending, "more": False}
        return reply
    if pending and pending.get("flow") == "recall_choice" and (pick := PICK.fullmatch(key)):
        i = ORDINALS.get(pick[3]) if pick[3] else conversation_clock.number(pick[1] or pick[2])
        if i and 1 <= i <= len(pending["choices"]):
            return await answer(db, uid, pending["query"], selected=pending["choices"][i - 1])
        reply = MessageReply(status="clarify", message="Choose a number from the list." if pending["query"]["en"] else "请回复列表内的序号。")
        reply._pending = pending
        return reply
    query = parse(text)
    if not query:
        return None
    selected = None
    if context and query["scope"] == context.kind and query["term"].lower() == context.title.lower():
        selected = str(context.id)
    return await answer(db, uid, query, selected=selected)
