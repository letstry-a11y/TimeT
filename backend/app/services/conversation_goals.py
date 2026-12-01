"""Weekly/monthly outcomes, with a persisted draft until each required fact is known."""
import re
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select

from app.models.deliverable import Deliverable
from app.models.goal import Goal, GoalStatus, GoalType
from app.models.task import Task, TaskStatus
from app.schemas.conversation import MessageLink, MessageReply
from app.schemas.deliverable import DeliverableCreate, DeliverablePatch
from app.services import conversation_drafts, deliverable_writes, deliverables, journal

PERIOD = r"(?P<period>本周|这周|下周|本月|这个月|下月|月度|周度|周|月)"
NEW = re.compile(r"(?:新建|建立|创建|添加|设定|设置)(?:一个|一项)?\s*" + PERIOD + r"目标\s*[：:]?\s*(?P<rest>.*)", re.S)
EDIT = re.compile(r"(?P<action>更新|完成|标记完成)\s*" + PERIOD + r"目标\s*[「《](?P<title>[^」》]+)[」》]\s*(?P<rest>.*)", re.S)
FIELD = re.compile(r"^(?P<label>英文标题|英文名称|标题|名称|季度目标|归到(?:季度目标)?|归入(?:季度目标)?|验收(?:条件)?|"
                   r"截止(?:日期|时间)?|下一步|进展|完成证据|证据)\s*(?:[：:]\s*|(?=[「《])|\s+)(?P<value>.*)$", re.S)
KEYS = {"英文标题": "title", "英文名称": "title", "标题": "title", "名称": "title",
        "季度目标": "quarter", "验收": "acceptance", "验收条件": "acceptance", "下一步": "next_step",
        "进展": "progress", "证据": "evidence", "完成证据": "evidence"}
QUARTER_ALIASES = {"技术": r"\btech(?:nical|nological)?\b|技术", "阅读": r"\bread(?:ing)?\b|阅读",
                   "英语": r"\benglish\b|英语", "运动": r"\b(?:exercise|fitness)\b|运动",
                   "人工智能": r"\bai\b|人工智能", "吉他": r"\bguitar\b|吉他"}
TRANSLATIONS = {"发送邮件": "Send the email", "邮件已发出": "The email has been sent",
                "发送对照表": "Send the comparison table", "对照表已发送": "The comparison table has been sent",
                "已完成初稿": "The first draft is complete", "初稿已完成": "The first draft is complete",
                "完成初稿": "Complete the first draft"}
PROMPTS = {
    "title": "请回复「英文标题：…」，例如「英文标题：Send the comparison table」。",
    "acceptance": "怎样判断交付完成？请回复「验收：…」，用英文写出可核对的条件。",
    "quarter": "请选择归属，回复「季度目标：完整名称」。",
    "progress": "请回复「进展：…」，用英文写下已发生的进展。",
    "evidence": "完成条件是靠什么确认的？请回复「证据：…」，用英文写下已交付的事实。",
    "next_step": "请回复「下一步：…」，用英文说明要做什么。",
    "due": "请回复「截止：YYYY-MM-DD」或「截止：YYYY-MM-DD HH:MM」，时间按北京理解。",
}


def plain(value):
    value = value.strip().rstrip("。").strip()
    for left, right in (("「", "」"), ("《", "》"), ('"', '"'), ("“", "”")):
        if value.startswith(left) and value.endswith(right):
            return value[1:-1].strip()
    return value


def split_fields(rest, allow_title=False):
    # Keep commas in titles and evidence unless the next token really is another field.
    labels = r"(?:英文标题|英文名称|标题|名称|季度目标|归到|归入|验收|截止|下一步|进展|完成证据|证据)"
    chunks = re.split(r"(?:\r?\n|[，,;；])\s*(?=" + labels + r")", rest.lstrip("，,；; \n"))
    values = {}
    for index, chunk in enumerate(chunks):
        if not chunk.strip():
            continue
        match = FIELD.fullmatch(chunk.strip())
        if match:
            label = match["label"]
            key = KEYS.get(label) or ("due" if label.startswith("截止") else "quarter")
            value = plain(match["value"])
        elif allow_title and index == 0:
            key, value = "title", plain(chunk)
        else:
            return None
        if key in values or not value:
            return None
        values[key] = value
    return values


def english(value):
    if not value:
        return None
    if value in TRANSLATIONS:
        return TRANSLATIONS[value]
    if re.search(r"[A-Za-z]", value) and not re.search(r"[\u3400-\u9fff]", value):
        return value
    return None


def anchor_for(period):
    today = journal.local_day(datetime.utcnow())
    month = "月" in period
    kind = "month" if month else "week"
    if period.startswith("下"):
        today = journal.period_window(kind, today)[1]
    return kind, today


def ask(draft, field, prefix=""):
    reply = MessageReply(status="clarify", message=(prefix + "\n" if prefix else "") + PROMPTS[field])
    reply._pending = {**draft, "awaiting": field}
    return reply


def link(item):
    return MessageLink(label=item["title"], href=f"/deliverables?kind={item['kind']}&date={item['period_start']}#task-{item['id']}")


def due_fields(raw, today):
    if raw in {"今天", "今日", "明天"}:
        return {"due_date": today + timedelta(days=raw == "明天")}
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(?:\s+([0-2]?\d)[:：]([0-5]\d))?", raw)
    if not match:
        return None
    try:
        day = date.fromisoformat(match[1])
        if not match[2]:
            return {"due_date": day}
        return {"due_at": datetime.combine(day, time(int(match[2]), int(match[3])), tzinfo=timezone(journal.BEIJING))}
    except ValueError:
        return None


async def open_quarters(db, uid, anchor):
    return (await db.scalars(select(Goal).where(
        Goal.user_id == uid, Goal.goal_type == GoalType.QUARTERLY, Goal.year == anchor.year,
        Goal.quarter == (anchor.month - 1) // 3 + 1, Goal.is_archived.is_(False),
        Goal.status.notin_((GoalStatus.CANCELLED, GoalStatus.COMPLETED)),
    ).order_by(Goal.title, Goal.id))).all()


async def matches_for(db, uid, kind, anchor, title):
    return (await db.execute(deliverables.task_query(uid).where(
        Deliverable.kind == kind, Deliverable.period_start == journal.period_window(kind, anchor)[0],
        Task.title == title,
    ).order_by(Task.id))).all()


async def save_new(db, uid, command, draft):
    fields = draft["fields"]
    if not (title := english(fields.get("title"))) or len(title) > 200:
        return ask(draft, "title", "目标名称将以英文保存，最多 200 个字符。")
    anchor = date.fromisoformat(draft["anchor"])
    goals = await open_quarters(db, uid, anchor)
    if not goals:
        return MessageReply(status="clarify", message="该季度还没有可用于交付的目标，请先建立一个季度目标。",
                            links=[MessageLink(label="查看目标", href="/goals")])
    name = fields.get("quarter", "")
    candidates = [g for g in goals if g.title.casefold() == name.casefold()]
    short = name.removesuffix("目标")
    if not candidates and short in QUARTER_ALIASES:
        candidates = [g for g in goals if re.search(QUARTER_ALIASES[short], g.title, re.I)]
        if short == "英语":
            candidates = [g for g in candidates if not re.search(QUARTER_ALIASES["阅读"], g.title, re.I)]
    if not name or len(candidates) != 1:
        titles = "、".join(g.title for g in (candidates or goals)[:8])
        return ask(draft, "quarter", f"可用季度目标有 {titles}。")
    goal = candidates[0]
    if not (acceptance := english(fields.get("acceptance"))):
        return ask(draft, "acceptance")
    values = {}
    if fields.get("next_step"):
        if not (step := english(fields["next_step"])):
            return ask(draft, "next_step")
        values["next_step"] = step
    if fields.get("due"):
        due = due_fields(fields["due"], date.fromisoformat(draft["today"]))
        if not due:
            return ask(draft, "due")
        values.update(due)
    kind = draft["kind"]
    rows = [row for row in await matches_for(db, uid, kind, anchor, title) if row[2].id == goal.id]
    if rows:
        items = [deliverables.item(row) for row in rows]
        same = (len(items) == 1 and items[0]["acceptance"] == acceptance and
                all(items[0][k] == v for k, v in values.items()))
        return MessageReply(status="answer" if same else "clarify",
                            message="这个周期已有相同目标。" if same else "这个周期已有同名交付，请核对现有目标。",
                            links=[link(item) for item in items])
    args = DeliverableCreate(request_id=f"chat:{command.client_message_id}", kind=kind, period_start=anchor,
                             title=title, acceptance=acceptance, goal_id=goal.id, **values)
    item = await deliverable_writes.create(db, uid, args)
    term = "周" if kind == "week" else "月"
    return MessageReply(status="saved", message=f"已建立{term}目标「{title}」，归到「{goal.title}」。验收条件为 {acceptance}。",
                        links=[link(item)])


async def save_update(db, uid, command, draft):
    anchor = date.fromisoformat(draft["anchor"])
    rows = await matches_for(db, uid, draft["kind"], anchor, draft["title"])
    if len(rows) != 1:
        return MessageReply(status="clarify", message="这个周期未能唯一定位该交付，请核对完整的英文标题。", links=[
            link(deliverables.item(row)) for row in rows[:8]] or [
            MessageLink(label="查看周期目标", href=f"/deliverables?kind={draft['kind']}&date={anchor}")])
    item = deliverables.item(rows[0])
    is_done = draft["flow"] == "finish"
    if item["status"] in deliverables.CLOSED:
        return MessageReply(status="answer", message="这项交付已经结束。", links=[link(item)])
    key = "evidence" if is_done else "progress"
    if draft.get("item_id") and (str(item["id"]), item["version"]) != (draft["item_id"], draft["item_version"]):
        next_draft = {**draft, "item_id": str(item["id"]), "item_version": item["version"],
                      "fields": {k: v for k, v in draft["fields"].items() if k != key}}
        return ask(next_draft, key, f"交付目标已经更新，当前验收条件是 {item['acceptance']}。请核对后再补充。")
    draft = {**draft, "item_id": str(item["id"]), "item_version": item["version"]}
    value = english(draft["fields"].get(key))
    if not value:
        return ask(draft, key, f"「{item['title']}」的验收条件是 {item['acceptance']}。")
    if is_done and (re.fullmatch(r"(?:done|finished|complete[d]?|yes|ok)[.! ]*", value, re.I)
                    or re.search(r"\b(?:not yet|pending|unsent|not sent|not complete[d]?)\b", value, re.I)):
        return ask(draft, "evidence", "请补充已交付的具体结果。")
    fields = {"progress_note": value}
    if is_done:
        fields["status"] = TaskStatus.DONE
    if draft["fields"].get("next_step"):
        if not (step := english(draft["fields"]["next_step"])):
            return ask(draft, "next_step")
        fields["next_step"] = step
    changed = await deliverable_writes.update(
        db, uid, item["id"], DeliverablePatch(request_id=f"chat:{command.client_message_id}",
                                              version=item["version"], **fields))
    action = "已根据你提供的证据标记完成" if is_done else "已更新进展"
    return MessageReply(status="saved", message=f"「{item['title']}」{action}。{value}", links=[link(changed)])


async def respond(db, uid, text, command, pending):
    new, edit = NEW.fullmatch(text), EDIT.fullmatch(text)
    token = str(command.client_message_id)
    root = None
    if text.endswith(("？", "?")):
        return None
    if new or edit:
        match = new or edit
        kind, anchor = anchor_for(match["period"])
        fields = split_fields(match["rest"], allow_title=bool(new))
        allowed = ({"title", "quarter", "acceptance", "due", "next_step"} if new else
                   {"progress", "next_step"} if match["action"] == "更新" else {"evidence"})
        if fields is None or not fields.keys() <= allowed:
            return MessageReply(status="clarify", message="请用名称和字段说明目标，例如「新建周目标：Send the table；"
                                "季度目标：Technical；验收：The table has been sent」。"
                                "更新已有目标可说「更新周目标「英文标题」，进展：…」。")
        flow = "create" if new else "progress" if match["action"] == "更新" else "finish"
        draft = dict(flow=flow, kind=kind, anchor=str(anchor), today=str(journal.local_day(datetime.utcnow())),
                     fields=fields, origin=token, turn=token, head=token, closed=False)
        if edit:
            draft["title"] = edit["title"]
    elif pending and pending.get("flow") in {"create", "progress", "finish"}:
        cancelled = text.strip() in {"取消", "取消草稿", "放弃", "算了"}
        fields = split_fields(text)
        if not cancelled and (not fields or set(fields) != {pending.get("awaiting")}):
            return None
        root = await conversation_drafts.current_root(db, uid, pending) if "origin" in pending else None
        if not root:
            return MessageReply(status="clarify", message="这份目标草稿已经更新或结束。请查看最新的目标或草稿。")
        if cancelled:
            conversation_drafts.advance(root, token, closed=True)
            return MessageReply(status="answer", message="这份目标草稿已取消。")
        draft = {**pending, "turn": token, "head": token, "fields": {**pending["fields"], **fields}}
    else:
        return None
    result = (await save_new(db, uid, command, draft) if draft["flow"] == "create"
              else await save_update(db, uid, command, draft))
    if root:
        conversation_drafts.advance(root, token, closed=result._pending is None)
    return result
