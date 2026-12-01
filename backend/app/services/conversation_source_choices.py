"""Choose a dated original by voice or text, using the same sources as the journal."""
import re
from datetime import date, datetime, timedelta
from uuid import UUID

from app.schemas.conversation import MessageLink, MessageReply
from app.services import conversation_drafts, journal, knowledge
from app.services.conversation_clock import number


DAY = r"今天|今日|昨天|昨日|前天|\d{4}-\d{2}-\d{2}"
DATED = re.compile(rf"(?:从|把|将)\s*({DAY})\s*(?:做的|的)?(?:工作记录|时间记录|记录|工作)(?:里|中)?"
                   r"(?:提炼|整理|总结)(?:出|成)?(?:一条|一个|一下)?(?:经验|心得|收获)")
DATED_EN = re.compile(r"draft (?:a lesson|an insight) from (today|yesterday|\d{4}-\d{2}-\d{2})"
                      r"(?:['’]s)? (?:work|time)?\s*records?", re.I)
PICK = re.compile(r"(?:就?选(?:择)?\s*)?(?:第\s*)?([0-9]{1,2}|[一二两三四五六七八九十]{1,3})\s*(?:条|个|项)?(?:吧)?"
                  r"|(?:choose|pick|select)(?: record)?\s+#?(\d{1,2})", re.I)
PAGE = 6


def parse_day(value, today):
    relative = {"今天": 0, "今日": 0, "today": 0, "昨天": -1, "昨日": -1, "yesterday": -1, "前天": -2}
    return today + timedelta(days=relative[value]) if value in relative else date.fromisoformat(value)


def source_label(row, en, limit=90):
    local_start = row.start_time + journal.BEIJING
    local_end = row.end_time + journal.BEIJING
    end = local_end.strftime("%H:%M" if local_start.date() == local_end.date() else "%Y-%m-%d %H:%M")
    note = row.note or row.goal_title or ("Time record" if en else "时间记录")
    return f"{local_start:%Y-%m-%d %H:%M}–{end} · {note[:limit]}"


async def choices(db, uid, command, en, *, day=None, page=0, previous=None):
    today = journal.local_day(datetime.utcnow())
    token = str(command.client_message_id)
    if previous:
        first, last = date.fromisoformat(previous["first"]), date.fromisoformat(previous["last"])
        unlinked = previous["unlinked"]
    else:
        first, last = (day, day) if day else (today - timedelta(days=6), today)
        unlinked = day is None
    rows = await knowledge.list_source_candidates(db, uid, from_day=first, to_day=last,
                                                 unlinked=unlinked, skip=page * PAGE, limit=PAGE + 1)
    labels, links, originals = [], [], []
    for i, row in enumerate(rows[:PAGE], 1):
        label = f"{i}. {source_label(row, en)}"
        labels.append(label)
        query = f"intent=knowledge&source_type={row.source_type}&source_id={row.source_id}&day={row.day}"
        links.append(MessageLink(label=label, href=f"/conversation?{query}"))
        originals.append([row.source_type, str(row.source_id)])
    scope = f"{first} – {last}" if first != last else str(first)
    if not rows:
        msg = ("No eligible completed records." if en else "没有符合条件的已完成记录。")
        return MessageReply(status="answer", message=f"{scope} · {msg}")
    intro = ("Choose a completed record by number." if en else "从这些已完成记录里选一条，比如回复「第一条」。")
    if unlinked:
        intro += " None has a knowledge link yet." if en else "这些记录尚未关联知识。"
    if len(rows) > PAGE:
        labels.append("Say “next page” for more." if en else "回复「下一页」可继续查看。")
    reply = MessageReply(status="clarify", message="\n".join([intro, *labels]), links=links)
    reply._pending = dict(flow="reflection_source", origin=previous["origin"] if previous else token,
                          head=token, turn=token, en=en, first=str(first), last=str(last), page=page,
                          unlinked=unlinked, more=len(rows) > PAGE, choices=originals,
                          node=previous["node"] if previous else (str(command.context_node_id) if command.context_node_id else None))
    return reply


async def respond(db, uid, command, key, pending, start_draft):
    matched = DATED.fullmatch(key) or DATED_EN.fullmatch(key)
    if matched:
        today = journal.local_day(datetime.utcnow())
        en = matched.re is DATED_EN
        try:
            day = parse_day(matched[1], today)
            if day == date.min or day > today:
                raise ValueError
        except ValueError:
            return MessageReply(status="clarify", message="Choose a valid date up to today." if en else "请给出今天或之前的有效日期。")
        return await choices(db, uid, command, en, day=day)
    if not pending or pending.get("flow") != "reflection_source":
        return None
    pick = PICK.fullmatch(key)
    more = key in {"下一页", "下一批", "next page"}
    cancel = key in {"取消", "算了", "不用了", "cancel"}
    if not (pick or more or cancel):
        return None
    en = pending["en"]
    root = await conversation_drafts.current_root(db, uid, pending)
    if not root:
        return MessageReply(status="clarify", message="This selection has changed. Use the latest turn." if en
                            else "这次选取已经更新或结束。请查看最新回复。")
    token = str(command.client_message_id)
    if cancel:
        conversation_drafts.advance(root, token, closed=True)
        return MessageReply(status="answer", message="Selection cancelled." if en else "已取消选取。")
    if more and pending["more"]:
        reply = await choices(db, uid, command, en, page=pending["page"] + 1, previous=pending)
        conversation_drafts.advance(root, token, closed=reply._pending is None)
        return reply
    index = number(pick[1] or pick[2]) if pick else None
    if not index or index > len(pending["choices"]):
        reply = MessageReply(status="clarify", message=f"Choose 1–{len(pending['choices'])} on this page." if en
                             else f"请从本页选第 1 至第 {len(pending['choices'])} 条。")
        reply._pending = pending
        return reply
    typ, raw_id = pending["choices"][index - 1]
    source_id = UUID(raw_id)
    node = UUID(pending["node"]) if pending["node"] else None
    if ((command.context_source_id and (command.context_source_type, command.context_source_id) != (typ, source_id))
            or (command.context_node_id and command.context_node_id != node)):
        reply = MessageReply(status="clarify", message="Your selection differs from the current item. Check it first." if en
                             else "所选记录与当前打开的条目不同，请核对后再选。")
        reply._pending = pending
        return reply
    source = await knowledge.get_source(db, uid, typ, source_id)
    if not pending["first"] <= str(source.day) <= pending["last"]:
        return MessageReply(status="clarify", message="The date of this record changed. Choose the date again." if en
                            else "这条原始记录的日期已更正，请按新的日期重新查找。")
    selected = command.model_copy(update=dict(context_source_type=typ, context_source_id=source_id, context_node_id=node))
    reply = await start_draft(db, uid, selected, None, en, source=source)
    conversation_drafts.advance(root, token, closed=True)
    return reply
