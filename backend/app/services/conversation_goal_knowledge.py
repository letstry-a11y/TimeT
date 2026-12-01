"""Read knowledge reached through a specific quarterly or yearly goal's actual records."""
import re
from datetime import timedelta
from uuid import UUID

from app.crud import goal as goal_crud
from app.models.goal import GoalType
from app.schemas.conversation import MessageLink, MessageReply
from app.services import journal, knowledge
from app.services.conversation_time import matching_goals, resolve_day

PAGE = 8
# These names select the existing time classifier, never a knowledge title or source.
ALIASES = {
    "技术": "tech", "技术能力": "tech", "technology": "tech", "technical": "tech", "tech": "tech",
    "阅读": "reading", "读书": "reading", "reading": "reading",
    "英语": "english", "english": "english", "运动": "exercise", "健身": "exercise", "fitness": "exercise",
    "exercise": "exercise", "人工智能": "ai", "ai": "ai", "吉他": "guitar", "guitar": "guitar",
    "足球": "football", "football": "football", "教育": "education", "education": "education", "timetracker": "timetracker",
}
QUARTER = r"(?:q\s*[1-4]|第?\s*[一二三四1-4]\s*季度)"
YEAR = r"(?:[1-9]\d{3}\s*年?|今年|本年度|去年|上年度|this year|last year|previous year)"
PERIOD = re.compile(rf"(?:{YEAR})\s*(?:{QUARTER})|(?:{QUARTER})\s*(?:of\s+)?(?:{YEAR})|"
                    rf"上(?:一个|个)?季度|本季度|这个季度|这季度|this quarter|last quarter|previous quarter|{YEAR}|{QUARTER}", re.I)
ITEMS = r"books?|knowledge(?: items?)?|insights?|lessons?|notes?|experiences?"
QUOTED = re.compile(r'「[^」]*」|《[^》]*》|“[^”]*”|"[^"]*"')
EN_ITEMS = rf"(?P<items>(?:{ITEMS})(?:\s*(?:and|or|,|/)\s*(?:{ITEMS}))*)"
ZH_ITEMS = r"(?P<items>(?:知识(?:条目)?|书籍?|心得|经验|笔记|收获)(?:[、和与或/]*(?:知识(?:条目)?|书籍?|心得|经验|笔记|收获))*)"
ZH_QUERY = re.compile(r"(?:查看|查询|看下|看看)?(?P<target>[^。？！?\n]{1,250}?)目标(?:下|中|里|的|所)?"
                      r"(?:关联|积累|留下|记录|产生|沉淀|收获|保存|连接|链接|对应|有)?(?:了|过|的)?(?:有)?(?:哪些|什么)"
                      r"(?P<arch>已归档的?|含归档的?)?" + ZH_ITEMS)
EN_QUERY = re.compile(r"(?:what|which|show|list|find)\s+(?:me\s+)?(?:the\s+)?(?P<arch>archived\s+)?"
                      + EN_ITEMS + r"\s+(?:(?:are|were|have been|came|did i (?:read|learn|gain|record)|"
                      r"i (?:learned|recorded)|did i link)\s+)?"
                      r"(?:(?:linked|connected|associated|recorded|learned|gained)\s+)?(?:to|from|for|under|with)\s+"
                      r"(?P<target>.+?)\s+goal(?:\s+(?:in|during|for))?", re.I)
NEXT = {"下一页", "看下一页", "更多", "继续查看", "next page", "show more", "more"}


def parse_period(raw):
    today = resolve_day("今天")
    value = raw.casefold()
    if value in {"上一个季度", "上个季度", "上季度", "last quarter", "previous quarter"}:
        day = journal.period_window("quarter", today)[0] - timedelta(days=1)
        return day.year, (day.month - 1) // 3 + 1
    if value in {"本季度", "这个季度", "这季度", "this quarter"}:
        return today.year, (today.month - 1) // 3 + 1
    year_match = re.search(r"[1-9]\d{3}", value)
    year = int(year_match[0]) if year_match else today.year - int(any(v in value for v in ("去年", "上年度", "last year", "previous year")))
    quarter_match = re.search(QUARTER, value)
    if quarter_match:
        digit = re.search("[一二三四1-4]", quarter_match[0])[0]
        return year, int(digit.translate(str.maketrans("一二三四", "1234")))
    return year, None


def periods_in(text):
    # A goal entitled "Reading 2025" still needs an independent period.
    unquoted = QUOTED.sub(lambda m: " " * len(m[0]), text)
    return list(PERIOD.finditer(unquoted))


def parse(text):
    line = text.strip().rstrip("。？！?! .").replace("’", "'")
    en = "目标" not in line
    if en:
        if not re.search(r"\bgoal\b", line, re.I):
            return None
        periods = periods_in(line)
        cleaned = line
        for label in reversed(periods):
            cleaned = cleaned[:label.start()] + " " + cleaned[label.end():].removeprefix("'s")
        cleaned = " ".join(cleaned.split())
        match = EN_QUERY.fullmatch(cleaned)
        if not match:
            match = re.fullmatch(r"(?:what|which)\s+(?P<arch>archived\s+)?" + EN_ITEMS +
                                 r"\s+(?:did|has)\s+(?P<target>.+?)\s+goal\s+(?:produce[d]?|generate[d]?|leave|yield)(?:\s+(?:in|for|during))?", cleaned, re.I)
    else:
        match = ZH_QUERY.fullmatch(line)
    if not match:
        return None
    target = match["target"]
    if not en:
        # The body of an explicit note or a time entry can itself contain a goal question.
        plain_target = QUOTED.sub("", target)
        if re.search(r"[:：]", plain_target) or re.match(
            r"^(?:记一条|我的(?:经验|心得)是|(?:记录|补录|计划|安排)\s*\d|建立主题|添加书|保存心得)", plain_target
        ):
            return None
        periods = periods_in(target)
        for label in reversed(periods):
            target = target[:label.start()] + target[label.end():]
    quoted = QUOTED.search(target)
    qualifiers = QUOTED.sub("", target)
    archived_goal = bool(re.search(r"\barchived\b|已?归档|已存档", qualifiers, re.I))
    if quoted:
        title = quoted[0][1:-1].strip()
    else:
        title = re.sub(r"\b(?:my|the|archived|annual|yearly|quarterly)\b|已?归档的?|已存档的?|年度", "", target, flags=re.I)
        title = title.strip().removeprefix("我的").removeprefix("的").removesuffix("的").strip()
    items = match["items"].casefold()
    kinds = []
    if not re.search(r"knowledge|知识", items):
        if re.search(r"books?|书", items):
            kinds.append("book")
        if re.search(r"insights?|lessons?|notes?|experiences?|心得|经验|笔记|收获", items):
            kinds.append("insight")
    archived = ("all" if (match["arch"] or "").startswith("含") else "archived") if match["arch"] else "active"
    return dict(period=parse_period(periods[0][0]) if len(periods) == 1 else None, title=title, kinds=kinds or [None],
                archived_goal=archived_goal, archived=archived, en=en)


def period_label(year, quarter, en):
    return f"{year} Q{quarter}" if quarter else (f"{year} annual" if en else f"{year} 年度")


def board_link(query, goal=None, node=None):
    year, quarter = query["period"]
    if not goal:
        return f"/goals?year={year}" + (f"&quarter={quarter}" if quarter else "")
    path = f"/knowledge?goal_id={goal.id}"
    if query["archived"] == "archived" or node and node.archived:
        path += "&view=archive"
        if query["kinds"] == ["book"]:
            path += "&kind=book"
    elif query["kinds"] == ["book"]:
        path += "&view=books"
    if query["kinds"] == ["insight"]:
        path += "&kind=insight"
    return path + (f"&node={node.id}" if node else "")


async def options_for(db, uid, query):
    year, quarter = query["period"]
    goals = []
    while True:
        rows = await goal_crud.get_goals(db, uid, year=year, quarter=quarter,
            goal_type=GoalType.QUARTERLY if quarter else GoalType.YEARLY, include_archived=True, skip=len(goals), limit=100)
        goals.extend(rows)
        if len(rows) < 100:
            break
    if query["archived_goal"]:
        goals = [g for g in goals if g.is_archived]
    title = query["title"]
    matches = matching_goals(goals, title, ALIASES.get(title.casefold())) if title else goals
    return goals, matches


def goal_label(goal, en):
    label = period_label(goal.year, goal.quarter if goal.goal_type == GoalType.QUARTERLY else None, en)
    archived = (" (archived)" if en else "（已归档目标）") if goal.is_archived else ""
    return f"{label} · {goal.title}{archived}"


async def selected_goal(db, uid, goal_id, query):
    goal = await goal_crud.get_goal(db, UUID(goal_id), uid)
    year, quarter = query["period"]
    expected_type = GoalType.QUARTERLY if quarter else GoalType.YEARLY
    if (goal and goal.year == year and goal.goal_type == expected_type
            and (not quarter or goal.quarter == quarter) and (not query["archived_goal"] or goal.is_archived)):
        return goal
    return None


def unavailable(query):
    message = ("This goal is no longer in the selected period. Please ask again." if query["en"]
               else "目标已不在所选范围内，请重新查询。")
    return MessageReply(status="clarify", message=message)


async def select_candidate(db, uid, text, pending):
    query, candidates = pending["query"], pending["choices"]
    number = re.fullmatch(r"(?:选(?:择)?\s*)?(?:第\s*)?(\d{1,2})(?:\s*个(?:目标)?)?|"
                          r"(?:choose|select|show)(?:\s+goal)?\s+#?(\d{1,2})", text, re.I)
    if number:
        index = int(number[1] or number[2]) - 1
        if not 0 <= index < len(candidates):
            reply = MessageReply(status="clarify", message="Choose a number from the list." if query["en"] else "请回复列表中的目标序号。")
            reply._pending = pending
            return reply
        choice = candidates[index]
    else:
        title = text.strip("「」《》“”\"").casefold()
        matches = [item for item in candidates if item["title"].casefold() == title]
        if not matches:
            return None
        if len(matches) > 1:
            reply = MessageReply(status="clarify", message="These goals have the same title. Choose a number."
                                 if query["en"] else "列表中有同名目标，请回复目标序号。")
            reply._pending = pending
            return reply
        choice = matches[0]
    goal = await selected_goal(db, uid, choice["id"], query)
    return await page(db, uid, goal, query) if goal and goal.title == choice["title"] else unavailable(query)


async def page(db, uid, goal, query, offsets=None):
    en = query["en"]
    # Each underlying service query retains owner, goal, archive, kind and confirmed-source filters.
    # Merge bounded pages for "books and insights" without dropping either type between requests.
    offsets = offsets or [0] * len(query["kinds"])
    items = []
    for i, kind in enumerate(query["kinds"]):
        rows = await knowledge.list_nodes(db, uid, kind=kind, goal_id=goal.id, archived=query["archived"],
                                          skip=offsets[i], limit=PAGE + 1)
        items.extend((r, i) for r in rows)
    items.sort(key=lambda pair: (pair[0].created_at, str(pair[0].id)))
    lines = [goal_label(goal, en)]
    links = []
    for node, i in items[:PAGE]:
        offsets[i] += 1
        kind = node.kind if en else {"book": "书", "insight": "经验", "topic": "主题"}[node.kind]
        note = (node.body or "").strip().splitlines()
        excerpt = note[0][:100] if node.kind == "insight" and note else ""
        title = node.title + ((" (archived)" if en else "（已归档）") if node.archived else "")
        lines.append(f"{kind} · {title}" + (f" — {excerpt}" if excerpt and not node.title.startswith(excerpt) and not excerpt.startswith(node.title) else ""))
        links.append(MessageLink(label=title, href=board_link(query, goal, node)))
    if not items:
        lines.append("No matching items are linked through confirmed time records." if en else "没有通过已确认的时间记录关联到这个目标的匹配条目。")
    more = len(items) > PAGE
    if more:
        lines.append("Reply “next page” for more." if en else "回复「下一页」可继续查看。")
    links.append(MessageLink(label="Open knowledge for this goal" if en else "查看此目标关联的知识", href=board_link(query, goal)))
    if query["archived"] == "all":
        links.append(MessageLink(label="Archived items for this goal" if en else "查看此目标已归档条目",
                                 href=f"/knowledge?goal_id={goal.id}&view=archive"))
    reply = MessageReply(status="answer", message="\n".join(lines), links=links)
    reply._pending = dict(flow="goal_knowledge", query=query, goal=str(goal.id), offsets=offsets, more=more)
    return reply


async def respond(db, uid, text, pending):
    key = text.strip().rstrip("。？！?! .").casefold()
    if pending and pending.get("flow") == "goal_knowledge_choice":
        reply = await select_candidate(db, uid, key, pending)
        if reply:
            return reply
    if pending and pending.get("flow") == "goal_knowledge" and key in NEXT:
        query = pending["query"]
        goal = await selected_goal(db, uid, pending["goal"], query)
        if goal is None:
            return unavailable(query)
        if not pending["more"]:
            return MessageReply(status="answer", message="That was the last page." if query["en"] else "上一条已是最后一页。",
                                links=[MessageLink(label=goal_label(goal, query["en"]), href=board_link(query, goal))])
        return await page(db, uid, goal, query, list(pending["offsets"]))
    if pending and pending.get("flow") == "goal_knowledge_period" and PERIOD.fullmatch(key):
        query = {**pending["query"], "period": parse_period(key)}
    else:
        query = parse(text)
    if query is None:
        return None
    en = query["en"]
    if not query["period"]:
        reply = MessageReply(status="clarify", message="Which year or quarter should I use?" if en else "要查看哪一年或哪个季度的目标？")
        reply._pending = {"flow": "goal_knowledge_period", "query": query}
        return reply
    goals, matches = await options_for(db, uid, query)
    if len(matches) == 1:
        return await page(db, uid, matches[0], query)
    candidates = (matches or goals)[:8]
    label = period_label(*query["period"], en)
    if en:
        message = f"{label} · " + ("Which goal did you mean? Reply with its number or full title."
                                  if candidates else "No matching goal was found for this period.")
    else:
        message = f"{label} · " + ("要查看哪个目标？请回复序号或完整名称。"
                                  if candidates else "该周期没有匹配的目标。")
    links = [MessageLink(label=f"{i}. {goal_label(g, en)}", href=board_link(query, g)) for i, g in enumerate(candidates, 1)]
    links.append(MessageLink(label=label + (" goals" if en else "目标"), href=board_link(query)))
    reply = MessageReply(status="clarify", message=message, links=links)
    if candidates:
        reply._pending = dict(flow="goal_knowledge_choice", query=query,
                              choices=[{"id": str(g.id), "title": g.title} for g in candidates])
    return reply
