"""Time and planning commands with explicit Beijing intervals and quarterly goal binding."""
import re
from datetime import date, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select

from app.crud import timelog as timelogs
from app.models.goal import Goal, GoalStatus, GoalType
from app.models.time_log import TimeLog, TimeLogStatus, TimeLogType
from app.schemas.conversation import MessageLink, MessageReply
from app.schemas.timelog import TimeLogManual, TimeLogPlanned, TimeLogUpdate
from app.services import conversation_clock, deliverables, journal, knowledge
from app.services.conversation_knowledge import book_for_source, create as save_knowledge, exact_nodes, node_link
from app.services.time_tracking import update_goal_accumulated_hours, validate_goal_for_tracking


DAY = r"(?:今天|今日|昨天|昨日|明天|\d{4}-\d{2}-\d{2})"
CLOCK = r"(?:[01]?\d|2[0-3])[:：][0-5]\d"
INTERVAL = rf"(?P<start>{CLOCK})\s*[-–—~～至到]\s*(?P<end>{CLOCK}|24[:：]00)"
ENTRY = re.compile(rf"(?:(?P<day1>{DAY})\s*)?(?P<action>时间记录|记录(?:时间)?|补录|时间计划|计划|安排)?"
                   rf"[\s：:]*(?:(?P<day2>{DAY})\s*)?{INTERVAL}(?:[\s，,]+|(?=[A-Za-z\u3400-\u9fff]))(?P<activity>.+)")
LOCATE = re.compile(rf"(?:查找|找到|查看|定位)\s*(?P<day>{DAY})?\s*{INTERVAL}(?:\s*的?(?:时间)?记录)?[。]?")
SOURCE_NOTE = re.compile(rf"从\s*(?P<day>{DAY})?\s*{INTERVAL}(?:\s*的)?(?:工作|阅读|时间记录|记录)?(?:中)?"
                         r"(?:提炼|记(?:录)?|写下)(?:一条)?(?:经验|心得|笔记)[：:]\s*(?P<body>.+)", re.S)

# Only known language is translated. Arbitrary English can be recorded against an explicit goal.
# Match the full activity first so a meeting about a book is never categorized as reading.
ACTIVITIES = (
    (r"阅读|读书|reading|read(?:ing)? books?", "Reading", "reading"),
    (r"英语学习|学英语|学习英语|英语|learn(?:ing)? english|english (?:study|practice)", "English study", "english"),
    (r"英语作业|english homework", "English homework", "english"),
    (r"羽毛球|打羽毛球|badminton", "Badminton", "exercise"),
    (r"健身|锻炼|运动|fitness|exercise", "Fitness", "exercise"),
    (r"练吉他|吉他|guitar(?: practice)?", "Guitar practice", "guitar"),
    (r"踢足球|足球训练|football practice", "Football practice", "football"),
    (r"足球(?:项目|硬件)(?:开发)?|football (?:hardware|project)(?: development)?", "Football project", "tech"),
    (r"项目会(?:议)?|project meeting", "Project meeting", "tech"),
    (r"ai\s*(?:agent|智能体)(?:\s*use)?|智能体使用|agent\s*use", "Agent use", "ai"),
    (r"ai\s*learning|ai\s*学习|学习\s*ai", "AI learning", "ai"),
    (r"timetracker(?: 开发| development)?", "TimeTracker development", "timetracker"),
    (r"上课|上课学习|attend class", "Attending class", "education"),
)
GOAL_WORDS = {
    "reading": r"\bread(?:ing)?\b|\bbooks?\b|阅读|读书",
    "english": r"\benglish\b|英语",
    "exercise": r"\b(?:exercise|fitness|workouts?)\b|运动|健身",
    "guitar": r"\bguitar\b|吉他",
    "football": r"\bfootball\b|足球",
    "tech": r"\b(?:tech|technical|technolog(?:ical|y))\b|技术",
    "ai": r"\bai\b|artificial intelligence|人工智能",
    "timetracker": r"time\s*tracker|时间记录工具",
    "education": r"\b(?:education|academic)\b|教育|课程",
}


def clarify(message, links=()):
    return MessageReply(status="clarify", message=message, links=list(links))


def resolve_day(raw):
    today = journal.local_day(datetime.utcnow())
    offset = {"今天": 0, "今日": 0, "昨天": -1, "昨日": -1, "明天": 1}
    if raw is None or raw in offset:
        return today + timedelta(days=offset.get(raw, 0))
    return date.fromisoformat(raw)


def stamp(day, raw):
    hour, minute = map(int, raw.replace("：", ":").split(":"))
    return journal.midnight_utc(day) + timedelta(hours=hour, minutes=minute)


def local_clock(stamp):
    return (stamp + journal.BEIJING).strftime("%H:%M")


def record_link(row, source_type="timelog", en=False):
    day = journal.local_day(row.start_time)
    href = f"/tracker?day={day}#log-{row.id}" if source_type == "timelog" else f"/dashboard?day={day}#entry-{row.id}"
    return MessageLink(label=row.note or ("View record" if en else "查看时间记录"), href=href)


def receipt(row, message, status="saved", source_type="timelog"):
    return MessageReply(status=status, message=message, links=[record_link(row, source_type)],
                        context_source_type=source_type, context_source_id=row.id)


async def query_day(db, user_id, day, en=False):
    opening = journal.midnight_utc(day)
    entries = await journal.entries_between(db, user_id, opening, opening + journal.DAY)
    summary = journal.day_summary(entries, day, datetime.utcnow())
    minutes = summary["actual_minutes"]
    lines = [f"{day} · {minutes:g} recorded minutes" if en else f"{day} · 已记录实际时间 {minutes:g} 分钟"]
    state = ({"actual": "actual", "planned": "planned", "skipped": "skipped", "running": "running"} if en
             else {"actual": "实际", "planned": "计划", "skipped": "未完成", "running": "计时中"})
    links = []
    for row in entries[:20]:
        end = local_clock(row.end_time) if row.end_time else ("now" if en else "进行中")
        lines.append(f"{local_clock(row.start_time)}–{end}  {row.note or row.title or row.category}（{state[row.state]}）")
        links.append(record_link(row, "timelog" if row.goal_id else "activity", en))
    if len(entries) > 20:
        lines.append(f"View all {len(entries)} entries in the daybook." if en else f"共 {len(entries)} 条，完整明细可在时间手帐查看。")
    links.append(MessageLink(label="Open daybook" if en else "打开当天手帐", href=f"/dashboard?day={day}"))
    return MessageReply(status="answer", message="\n".join(lines), links=links)


async def week_overview(db, user_id, kind, goal_query):
    day = resolve_day("今天")
    begin, end = journal.period_window(kind, day)
    period = {"week": "本周", "month": "本月"}[kind]
    if goal_query:
        board = await deliverables.period_view(db, user_id, kind, day)
        rows = board["items"]
        states = {"todo": "待开始", "in_progress": "进行中", "done": "已完成", "cancelled": "已取消"}
        lines = [f"{period}看板有 {len(rows)} 项交付目标。"]
        for item in rows[:12]:
            lines.append(f"{item['title']}（{states[item['status'].value]}）")
        return MessageReply(status="answer", message="\n".join(lines),
                            links=[MessageLink(label="查看目标与验收条件", href=f"/deliverables?kind={kind}&date={day}")])
    start, stop = journal.midnight_utc(begin), min(datetime.utcnow(), journal.midnight_utc(end))
    entries = await journal.entries_between(db, user_id, start, stop)
    actual = list(journal.actual_intervals(entries, start, stop))
    minutes = journal.minutes((a, b) for _, a, b in actual)
    return MessageReply(status="answer", message=f"{period}截至目前有 {len(actual)} 条实际记录，去除重叠后共 {minutes:g} 分钟。",
                        links=[MessageLink(label="查看复盘", href=f"/reviews?kind={kind}&date={day}")])


def classify(activity):
    for pattern, note, category in ACTIVITIES:
        if re.fullmatch(pattern, activity, re.I):
            return note, category
    return (activity, None) if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 &()'./_-]{0,240}", activity) else (None, None)


def matching_goals(goals, title, category=None):
    """Prefer an exact title; a category may match several goals and needs clarification."""
    matches = [g for g in goals if g.title.casefold() == title.casefold()]
    if not matches and category:
        matches = [g for g in goals if re.search(GOAL_WORDS[category], g.title, re.I)]
        if category == "english":
            matches = [g for g in matches if not re.search(GOAL_WORDS["reading"], g.title, re.I)]
    return matches


async def reading_receipt(db, uid, row, reply, title, planned):
    if not title or planned:
        return reply
    books = await exact_nodes(db, uid, title, "book")
    if len(books) == 1:
        book = await knowledge.add_source(db, uid, books[0].id, "timelog", row.id)
        reply.message += f"已关联书架上的《{title}》。"
        reply.links.append(node_link(book))
        reply.context_node_id = book.id
    elif books:
        reply.message += f"书架有多本《{title}》。请选中目标书籍和这条时间记录，再说「关联这本书与这条记录」。"
        reply.links.extend(node_link(book) for book in books)
    else:
        reply.message += "书架暂无这个书名，阅读时间已保留。"
    return reply


async def record(db, user_id, match, default_day=None, default_action=None):
    raw_day = match["day1"] or match["day2"] or default_day
    if match["day1"] and match["day2"] and match["day1"] != match["day2"]:
        return clarify("同一条消息包含两个日期，请指定一个日期。")
    day = resolve_day(raw_day)
    start, end = stamp(day, match["start"]), stamp(day, match["end"])
    if end <= start:
        return clarify("请提供当天先后明确的起止时间。跨日记录请按北京时间午夜拆开。")
    planned = (match["action"] or default_action) in {"计划", "安排", "时间计划"}
    if not planned and end > datetime.utcnow():
        return clarify("结束时间还没到。若要安排未来的活动，请在时段前加「计划」。")
    activity = match["activity"].strip().rstrip("。")
    goal_title = None
    explicit = re.fullmatch(r"(.+?)\s*(?:[,，]\s*)?(?:归到|归入|关联目标|目标)\s*[「《]([^」》]+)[」》]", activity)
    if explicit:
        activity, goal_title = explicit[1].strip(), explicit[2]
    book = re.fullmatch(r"(?:阅读|读书|读|reading|read)\s*《([^《》\n]{1,300})》", activity, re.I)
    book_title = book[1].strip() if book else None
    note, category = (f"Reading: {book_title}", "reading") if book_title else classify(activity)
    if not note:
        return clarify("请提供一项活动及其英文备注，例如「记录 08:00–08:45 阅读」。"
                       "自定义活动可用「记录 09:00–10:00 Peer review，归到「季度目标完整名称」」。")
    unavailable = [GoalStatus.CANCELLED, GoalStatus.PAUSED]
    if planned:
        unavailable.append(GoalStatus.COMPLETED)
    goals = (await db.scalars(select(Goal).where(
        Goal.user_id == user_id, Goal.year == day.year, Goal.goal_type == GoalType.QUARTERLY,
        Goal.quarter == (day.month - 1) // 3 + 1, Goal.is_archived.is_(False),
        Goal.status.notin_(unavailable),
    ).order_by(Goal.title, Goal.id))).all()
    matches = matching_goals(goals, goal_title or activity, None if goal_title else category)
    if len(matches) != 1:
        candidates = matches or goals
        titles = "、".join(f"「{g.title}」" for g in candidates[:8])
        if not goals:
            return clarify(f"{day.year} 年第 {(day.month - 1) // 3 + 1} 季度没有可用目标。请先建立季度目标。",
                           [MessageLink(label="查看季度目标", href="/goals")])
        if goal_title and len(matches) > 1:
            return clarify("同一季度有重名目标。请先区分目标名称，再重发这条记录。",
                           [MessageLink(label="查看季度目标", href="/goals")])
        reply = clarify(f"请选择这段时间的季度目标，回复「归到「目标完整名称」」。可选目标有{titles}。")
        verb = "计划" if planned else "记录"
        reply._pending = {"flow": "time_goal", "request": f"{verb} {day} {match['start']}–{match['end']} {activity}"}
        return reply
    goal = matches[0]
    await validate_goal_for_tracking(db, user_id, goal.id)
    overlaps = await journal.entries_between(db, user_id, start, end)
    for row in overlaps:
        if row.start_time == start and row.end_time == end and row.goal_id == goal.id and row.note == note:
            wanted_state = "planned" if planned else "actual"
            if row.state == wanted_state:
                return await reading_receipt(db, user_id, row, receipt(row, "这笔时间已有相同记录。", "answer"),
                                             book_title, planned)
    await journal.assert_free_interval(db, user_id, start, end)
    values = dict(goal_id=goal.id, start_time=start, end_time=end, note=note)
    if planned:
        row = await timelogs.create_planned(db, user_id, TimeLogPlanned(**values))
        suffix = "已列为待确认计划。这个入口尚未安排到点提醒。"
    else:
        row = await timelogs.create_manual_entry(db, user_id, TimeLogManual(**values))
        await update_goal_accumulated_hours(db, goal.id)
        suffix = f"已计入实际时间 {int((end - start).total_seconds() / 60)} 分钟。"
    reply = receipt(row, f"{day} {local_clock(start)}–{local_clock(end)} · {note} · {goal.title}。{suffix}")
    if planned:
        reply.links.append(MessageLink(label="查看今日", href="/dashboard"))
    return await reading_receipt(db, user_id, row, reply, book_title, planned)


class BatchClarification(Exception):
    """Exit the outer savepoint so a partially understood list cannot partially commit."""
    def __init__(self, reply):
        self.reply = reply
        super().__init__(reply.message)


NEXT_ENTRY = rf"(?:{DAY}\s*)?(?:时间记录|记录(?:时间)?|补录|时间计划|计划|安排)?[\s：:]*(?:{DAY}\s*)?{CLOCK}\s*[-–—~～至到]"


async def record_batch(db, user_id, text):
    chunks = re.split(r"[,，；;。、\n]+\s*(?=" + NEXT_ENTRY + r")", text)
    if len(chunks) == 1:
        return None
    if len(chunks) > 12:
        return clarify("请把超过 12 段的时间分成几条消息。")
    parsed = [ENTRY.fullmatch(conversation_clock.normalize(chunk.strip())) for chunk in chunks]
    if not all(parsed):
        return clarify("未能辨认整组时段。请为每一段写明起止时间和活动，再一起发送。")
    results = []
    day = action = None
    for index, match in enumerate(parsed, 1):
        day = match["day1"] or match["day2"] or day
        action = match["action"] or action
        try:
            result = await record(db, user_id, match, day, action)
        except (ValueError, OverflowError):
            result = clarify("请核对日期和起止时间。")
        except HTTPException as error:
            if error.status_code not in (400, 404, 409, 422):
                raise
            result = clarify("该时段与已有记录或计划重叠。" if error.detail == "This interval already contains an entry or plan"
                             else "请核对该段时间和所选目标。")
        if result.status == "clarify":
            result._pending = None
            result.message = f"第 {index} 段需要核对，本次整组未新增记录。{result.message} 请修改后重发整组时段。"
            raise BatchClarification(result)
        results.append(result)
    return MessageReply(status="saved" if any(r.status == "saved" for r in results) else "answer",
                        message="\n".join(f"{i}. {r.message}" for i, r in enumerate(results, 1)),
                        links=list({link.href: link for r in results for link in r.links}.values()))


async def selected_change(db, user_id, command, recent, match, confirm):
    source_id = command.context_source_id
    source_type = command.context_source_type
    if source_id is None and not command.context_node_id and recent:
        source_id, source_type = recent.context_source_id, recent.context_source_type
    if source_type != "timelog" or not source_id:
        return clarify("请先定位要操作的时间记录，例如「查找今天 12:00–12:45 的记录」。")
    row = await db.scalar(select(TimeLog).where(TimeLog.user_id == user_id, TimeLog.id == source_id))
    if not row or row.is_running or not row.end_time:
        return clarify("请选择一条有明确起止时间的目标记录。")
    is_plan = row.log_type == TimeLogType.PLANNED
    if confirm and (not is_plan or row.status == TimeLogStatus.NOT_COMPLETED):
        return clarify("请选择一项待确认计划。")
    if confirm and row.status == TimeLogStatus.COMPLETED:
        return receipt(row, "这项计划已确认完成。", "answer")
    start, end = row.start_time, row.end_time
    if match:
        day = journal.local_day(start)
        start = stamp(day, match["start"])
        end = stamp(day, match["end"])
        if end <= start:
            return clarify("结束时间应晚于开始时间。")
    if (confirm or not is_plan or row.status == TimeLogStatus.COMPLETED) and end > datetime.utcnow():
        return clarify("这段时间还没结束。请提供已完成的实际时段。")
    await journal.assert_free_interval(db, user_id, start, end, exclude=row.id)
    if match:
        row = await timelogs.update_timelog(db, row, TimeLogUpdate(start_time=start, end_time=end))
    if confirm:
        row = await timelogs.update_status(db, row, TimeLogStatus.COMPLETED)
    await update_goal_accumulated_hours(db, row.goal_id)
    action = "计划已确认完成" if confirm else "已更正时段"
    return receipt(row, f"{action}。{row.note or '时间记录'} · {local_clock(start)}–{local_clock(end)}。")


async def locate(db, user_id, match, command, context):
    day = resolve_day(match["day"])
    start, end = stamp(day, match["start"]), stamp(day, match["end"])
    if end <= start:
        return clarify("请核对要查找的起止时间。")
    rows = [row for row in await journal.entries_between(db, user_id, start, end)
            if row.start_time == start and row.end_time == end]
    if len(rows) != 1:
        return clarify("没有唯一匹配的记录，请在当天手帐核对时段。",
                       [MessageLink(label="打开当天手帐", href=f"/dashboard?day={day}")])
    row = rows[0]
    kind = "timelog" if row.goal_id else "activity"
    if command.context_source_id and (command.context_source_id != row.id or command.context_source_type != kind):
        return clarify("口述时段与当前选中的记录不同。请先选中你要使用的来源。")
    if "body" in match.groupdict():
        body = match["body"].strip()
        linked = command.model_copy(update={"context_source_type": kind, "context_source_id": row.id})
        if context is None:
            context = await book_for_source(db, user_id, kind, row.id)
        return await save_knowledge(db, user_id, "insight", body.splitlines()[0][:80], body, context, linked)
    return receipt(row, f"找到 {day} {local_clock(start)}–{local_clock(end)} 的记录「{row.note or row.title or row.category}」。",
                   "answer", kind)


async def respond(db, user_id, text, command, recent, pending=None, context=None):
    key = re.sub(r"\s+", "", text).rstrip("。？！?")
    day_query = re.fullmatch(r"(?:查看|查询|看下|查一下)?(今天|今日|昨天|昨日)(?:的)?(?:时间|时间记录|记录|进展)", key)
    if day_query:
        return await query_day(db, user_id, resolve_day(day_query[1]))
    week_query = re.fullmatch(r"(?:查看|查询|看下)?(本周|本月|这周|这个月)(?:的)?(目标|复盘|进展|总结)", key)
    if week_query:
        return await week_overview(db, user_id, "week" if "周" in week_query[1] else "month", week_query[2] == "目标")
    match = SOURCE_NOTE.fullmatch(text) or LOCATE.fullmatch(text)
    try:
        if match:
            return await locate(db, user_id, match, command, context)
        if key in {"完成", "已完成", "完成了", "已经完成了", "按计划完成", "按计划完成了", "做完了"} and not text.endswith(("?", "？")):
            return await selected_change(db, user_id, command, recent, None, True)
        correction = re.fullmatch(r"(?:更正(?:时段|时间)?(?:为)?|把(?:这条|刚才的)(?:时间|记录)(?:改为|改成))\s*" + INTERVAL + r"[。]?", text)
        completed = re.fullmatch(r"(?:这项)?计划(?:已|已经)?完成(?:了)?(?:[,，]\s*实际(?:时间)?\s*" + INTERVAL + r")?[。]?", text)
        if correction or completed:
            times = correction or (completed if completed["start"] else None)
            return await selected_change(db, user_id, command, recent, times, bool(completed))
        batch = await record_batch(db, user_id, text)
        if batch is not None:
            return batch
        match = ENTRY.fullmatch(conversation_clock.normalize(text))
        if not match and pending and pending.get("flow") == "time_goal":
            pick = re.fullmatch(r"(?:归到|归入)\s*[「《]([^」》]+)[」》][。]?", text)
            if pick:
                match = ENTRY.fullmatch(f"{pending['request']}，归到「{pick[1]}」")
        if match:
            return await record(db, user_id, match)
    except OverflowError:
        return clarify("这个日期超出可记录范围，请核对年月日。")
    except ValueError as e:
        # Only the date parser can receive a structurally valid but nonexistent date.
        if "day is out of range" in str(e) or "month must be" in str(e) or "year 0" in str(e):
            return clarify("这个日期不存在，请核对年月日。")
        raise
    return None
