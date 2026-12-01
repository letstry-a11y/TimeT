"""Read calendar reviews and archive an explicitly confirmed preview through chat."""
import re
from datetime import date, datetime
from urllib.parse import urlencode

from fastapi import HTTPException

from app.schemas.conversation import MessageLink, MessageReply
from app.schemas.journal import ArchiveInput
from app.services import conversation_drafts, knowledge
from app.services.journal import DAY, local_day, period_window
from app.services.review_archives import latest_version, stage_archive
from app.services.reviews import build_review


PERIODS = {
    "week": ("周", "week"), "month": ("月", "month"), "quarter": ("季度", "quarter"),
    "year": ("年", "year"), "five_year": ("五年周期", "five-year period"),
}
RELATIVE = {
    "周": "week", "星期": "week", "月": "month", "季度": "quarter", "季": "quarter",
    "年": "year", "五年周期": "five_year", "五年": "five_year",
}
ZH_REVIEW = re.compile(
    r"(?P<verb>查看|查询|看看|看一下|看下|看|回顾|总结一下|总结下|总结|预览|保存|归档)?\s*"
    r"(?P<period>(?:这|本|今|上|去)(?:一|个|一个)?(?:五年周期|五年|星期|季度|年|月|周|季)"
    r"|(?:19|20|21)\d{2}年(?:第?[1-4一二三四]季度|(?:1[0-2]|0?[1-9])月)?)"
    r"(?:的)?(?:时间|工作|个人|知识)?(?:复盘|回顾|总结|总结报告)?(?:一下)?"
)
EN_REVIEW = re.compile(
    r"(?:please\s+)?(?P<verb>show|view|open|preview|review|summari[sz]e|archive|save)?\s*"
    r"(?:(?:me|my|the)\s+)*(?P<when>this|last|previous|current)\s+"
    r"(?P<unit>five[- ]year (?:period|cycle)|week|month|quarter|year)(?:['’]s)?"
    r"(?:\s+(?:(?:time|work|knowledge)\s+)?(?:review|summary))?", re.I
)
EN_UNIT = {"week": "week", "month": "month", "quarter": "quarter", "year": "year"}
CONFIRM = {"确认归档", "保存这次复盘", "归档这次复盘", "confirm archive", "save this review", "archive this review"}
ACTIVITIES = {"rest": ("休息", "Rest"), "travel": ("出行", "Travel"),
              "daily": ("日常事务", "Daily activities"), "other": ("其他", "Other activities")}
CANCEL = {"取消归档", "取消这次归档", "cancel archive", "discard this review draft"}


def review_request(text, today):
    key = text.strip().rstrip("。.!！?？").strip()
    dated_zh = re.fullmatch(r"(?:查看|看|归档|保存)?\s*(\d{4}-\d{2}-\d{2})\s*所在(?:的)?(五年周期|周|月|季度|年)(?:的)?复盘", key)
    dated_en = re.fullmatch(r"(?:show|review|preview|archive|save) (?:the )?(five-year period|week|month|quarter|year)(?: review)? (?:of|containing) (\d{4}-\d{2}-\d{2})", key, re.I)
    if dated_zh or dated_en:
        stamp, unit = dated_zh.groups() if dated_zh else tuple(reversed(dated_en.groups()))
        try:
            anchor = date.fromisoformat(stamp)
        except ValueError:
            return None
        if not 1900 <= anchor.year <= 2200:
            return None
        kind = RELATIVE[unit] if dated_zh else EN_UNIT.get(unit.lower(), "five_year")
        return kind, anchor, bool(dated_en), key.lower().startswith(("归档", "保存", "archive", "save"))
    match = ZH_REVIEW.fullmatch(key)
    if match and (match["verb"] or any(word in key for word in ("复盘", "回顾", "总结"))):
        token = match["period"]
        if token[0].isdigit():
            year = int(token[:4])
            quarter = re.search(r"([1-4一二三四])季度", token)
            month = re.search(r"年(\d+)月", token)
            if quarter:
                digit = quarter[1].translate(str.maketrans("一二三四", "1234"))
                kind, day = "quarter", date(year, int(digit) * 3 - 2, 1)
            elif month:
                kind, day = "month", date(year, int(month[1]), 1)
            else:
                kind, day = "year", date(year, 1, 1)
        else:
            unit = re.sub(r"^[这本今上去](?:一个|一|个)?", "", token)
            kind, day = RELATIVE[unit], today
            if token.startswith(("上", "去")):
                day = period_window(kind, today)[0] - DAY
        return kind, day, False, match["verb"] in {"保存", "归档"}
    match = EN_REVIEW.fullmatch(key)
    if match and (match["verb"] or "review" in key.lower() or "summary" in key.lower()):
        unit = match["unit"].lower()
        kind = "five_year" if unit.startswith("five") else EN_UNIT[unit]
        day = period_window(kind, today)[0] - DAY if match["when"].lower() in {"last", "previous"} else today
        return kind, day, True, (match["verb"] or "").lower() in {"archive", "save"}
    return None


def knowledge_request(text, today):
    key = text.strip().rstrip("。.!！?？").strip()
    question = re.fullmatch(
        r"(?:查看|查询|看看|看下)?(?:我)?(?P<period>(?:本|这|上|今|去)(?:个|一个)?(?:五年周期|季度|周|月|年))"
        r"(?:我)?(?:的)?(?P<basis>新登记|新增|新记|新写|新加|新收录|工作(?:中|后来)?留下|工作(?:中|后来)?积累|实际记录关联)"
        r"(?:了|的)?(?:哪些|的|了什么|有什么)?(?P<kind>书籍|书|心得|笔记|经验|知识)(?:有哪些|有什么)?", key)
    if question:
        period = review_request(question["period"] + "复盘", today)
        if not period:
            return None
        basis = "added" if question["basis"].startswith("新") else "source"
        kinds = {"书": "book", "书籍": "book", "知识": None}
        return period[0], period[1], False, basis, kinds.get(question["kind"], "insight")
    english = re.fullmatch(
        r"(?:what|which) (books|insights|lessons|knowledge)(?: items)? (?:did i (add|register)|came from (?:my )?(work)) "
        r"(this|last|previous) (week|month|quarter|year|five-year period)", key, re.I)
    if english:
        period = review_request(f"review {english[4]} {english[5]}", today)
        kind = {"books": "book", "knowledge": None}.get(english[1].lower(), "insight")
        return period[0], period[1], True, "source" if english[3] else "added", kind
    return None


async def period_items(db, user_id, request, today):
    kind, anchor, en, basis, item_kind = request
    first, after = period_window(kind, anchor)
    last = min(today, after - DAY)
    rows = await knowledge.list_nodes(db, user_id, kind=item_kind, period_basis=basis, from_day=first,
                                      to_day=last, archived="all", summary=True, limit=7)
    params = {"period_basis": basis, "from_day": first, "to_day": last}
    if item_kind == "book":
        params["view"] = "books"
    elif item_kind == "insight":
        params["kind"] = "insight"
    path = "/knowledge?" + urlencode(params)
    description = (("Date added" if en else "按知识登记日期") if basis == "added"
                   else ("Date of original record" if en else "按实际工作或生活记录日期"))
    lines = [f"{first}–{last} · {description}"]
    if not rows:
        lines.append("No matching books or insights." if en else "这个时段没有符合条件的书或心得。")
    elif len(rows) > 6:
        lines.append("Showing six entries. The full list is available below." if en else "先列出 6 条，可打开列表查看全部。")
    links = []
    for row in rows[:6]:
        lines.append("· " + row.title)
        links.append(MessageLink(label=row.title, href=path + "&node=" + str(row.id)))
    links.append(MessageLink(label="Open filtered library" if en else "查看这一时段的知识", href=path))
    return MessageReply(status="answer", message="\n".join(lines), links=links)


def preview_link(kind, start, en):
    return MessageLink(label="Open full review" if en else "查看完整复盘", href=f"/reviews?kind={kind}&date={start}")


def with_draft(reply, draft):
    reply._pending = draft
    return reply


def render_preview(report, latest, draft, en, archive_requested):
    period = PERIODS[report["kind"]][int(en)]
    end = report["as_of"]
    label = f'{report["start"]}–{end}'
    minutes = report["minutes"]
    knowledge = report.get("knowledge") or {}
    books, insights = knowledge.get("books", 0), knowledge.get("insights", 0)
    sources = knowledge.get("linked_sources", 0)
    if en:
        lines = [f'{period.capitalize()} review · {label}', f'{report["entries"]} actual entries, {minutes:g} minutes after removing overlaps.',
                 f'{books} books and {insights} insights added. {sources} original entries from this period are linked to knowledge.']
    else:
        lines = [f'{period}复盘 · {label}', f'{report["entries"]} 条实际记录，去除重叠后共 {minutes:g} 分钟。',
                 f'新登记 {books} 本书、{insights} 条心得。本期有 {sources} 段实际记录已关联知识。']
    if report["distribution"]:
        top = report["distribution"][0]
        title = top["title"] or ACTIVITIES.get(top["category"], ("其他", "Other activities"))[int(en)]
        lines.append(f'Most time: {title} · {top["minutes"]:g} min.' if en else f'投入最多的是「{title}」，共 {top["minutes"]:g} 分钟。')
    links = [preview_link(report["kind"], draft["body"]["anchor"], en)]
    for basis, total, label in (("added", books + insights, "New knowledge" if en else "新登记的知识"),
                                ("source", sources, "Knowledge from these records" if en else "源自本期记录的知识")):
        if total:
            params = {"period_basis": basis, "from_day": report["start"], "to_day": report["as_of"]}
            links.append(MessageLink(label=label, href="/knowledge?" + urlencode(params)))
    if latest:
        lines.append(f'Existing archive v{latest.version}. Its reflection and next step will be kept unless edited.' if en
                     else f'已有归档 v{latest.version}，会沿用其中的反思和下一步。')
        links.append(MessageLink(label="Open saved version" if en else "查看已存版本", href=f"/reviews?saved={latest.id}"))
    lines.append('Reply “Confirm archive” to save, or add “Reflection: …” or “Next step: …”.' if en
                 else '想保存这次复盘，可以回复「确认归档」。也可以先补充「反思：……」或「下一步：……」。')
    reply = MessageReply(status="clarify" if archive_requested else "answer", message="\n".join(lines), links=links)
    return with_draft(reply, draft)


async def respond(db, user_id, text, command, pending):
    today = local_day(datetime.utcnow())
    question = knowledge_request(text, today)
    if question:
        return await period_items(db, user_id, question, today)
    match = review_request(text, today)
    if match:
        kind, day, en, archive_requested = match
        start, _ = period_window(kind, day)
        if start > today:
            return MessageReply(status="clarify", message="This period has not started yet." if en else "这个复盘周期还没有开始。")
        report = await build_review(db, user_id, kind, start)
        latest = await latest_version(db, user_id, kind, start)
        body = ArchiveInput(kind=kind, anchor=day, evaluated_at=report["evaluated_at"], fingerprint=report["fingerprint"],
                            base_version=latest.version if latest else 0, reflection=latest.reflection if latest else "",
                            next_step=latest.next_step if latest else "")
        token = str(command.client_message_id)
        draft = dict(flow="review", origin=token, head=token, turn=token, closed=False, en=en, body=body.model_dump(mode="json"))
        return render_preview(report, latest, draft, en, archive_requested)

    key = text.strip().rstrip("。.!！").casefold()
    edit = re.fullmatch(r"(反思|感想|下一步|reflection|next step)\s*[：:]\s*(\S.*)", text.strip(), re.I | re.S)
    if not pending or pending.get("flow") != "review":
        if key in CONFIRM:
            return MessageReply(status="clarify", message="Open the review you want to archive first." if key.isascii() else "请先打开要归档的复盘，例如「查看上周复盘」。")
        return None
    if not edit and key not in CONFIRM | CANCEL:
        return None
    en = pending["en"]
    root = await conversation_drafts.current_root(db, user_id, pending)
    body = ArchiveInput.model_validate(pending["body"])
    link = preview_link(body.kind, body.anchor, en)
    if root is None:
        return MessageReply(status="clarify", message="This preview changed or closed. Open the review again." if en else "这次预览已更新或关闭，请重新打开复盘。", links=[link])
    token = str(command.client_message_id)
    if key in CANCEL:
        conversation_drafts.advance(root, token, closed=True)
        return MessageReply(status="answer", message="Archive cancelled." if en else "已取消这次归档。", links=[link])
    if edit:
        field = "next_step" if edit[1].casefold() in {"下一步", "next step"} else "reflection"
        value = edit[2].strip()
        if len(value) > (3000 if field == "next_step" else 12000):
            reply = MessageReply(status="clarify", message="Please shorten the note and try again." if en else "这段文字过长，请精简后再发。")
        else:
            setattr(body, field, value)
            reply = MessageReply(status="clarify", message=(f'Draft updated. Reply “Confirm archive” to save.\n{value}' if en else f'已更新复盘草稿。回复「确认归档」即可保存。\n{value}'), links=[link])
        conversation_drafts.advance(root, token)
        return with_draft(reply, {**pending, "turn": token, "body": body.model_dump(mode="json")})
    try:
        archive = await stage_archive(db, user_id, body)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        conversation_drafts.advance(root, token, closed=True)
        return MessageReply(status="clarify", message="The records or saved version changed. Review the latest figures before archiving." if en else "记录或归档版本已有变化，请重新查看这段时间的复盘，再确认归档。", links=[link])
    conversation_drafts.advance(root, token, closed=True)
    return MessageReply(status="saved", message=f'Review archived · v{archive.version}.' if en else f'复盘已归档 · v{archive.version}。',
                        links=[MessageLink(label="Open archived review" if en else "查看归档复盘", href=f"/reviews?saved={archive.id}")])
