"""Voluntary rewards for a chosen completed goal. No action here completes a goal."""
import re
from datetime import datetime
from uuid import UUID

from sqlalchemy import select

from app.models.goal import Goal, GoalStatus
from app.models.journal import GoalReward
from app.schemas.conversation import MessageLink, MessageReply
from app.schemas.journal import RewardInput
from app.services import conversation_drafts
from app.services.conversation_clock import number
from app.services.goal_rewards import list_rewards, reward_goal, stage_reward
from app.services.journal import local_day


MENU = re.compile(r"(?:查看|看看|列出|我)?\s*(?:(今年|去年|\d{4})\s*年?)?\s*(?:有哪些|能|可以|可)"
                  r"(?:领取奖励|选奖励|庆祝)(?:的)?(?:已完成的?)?目标")
MENU_EN = re.compile(r"(?:show|list)(?: my)? (?:reward-eligible goals|goals (?:i can|to) celebrate)(?: for (\d{4}))?", re.I)
COLLECTED = re.compile(r"(?:查看|看看|列出)?(?:我的|我)?\s*(?:(今年|去年|\d{4})\s*年?)?\s*(?:的)?(?:已领取的|已收藏的|完成)?奖励")
COLLECTED_EN = re.compile(r"(?:show|list) (?:my )?(?:collected )?rewards(?: for (\d{4}))?", re.I)
CHOICE = re.compile(r"(?:选(?:择)?\s*)?(?:第\s*)?([0-9]{1,2}|[一二两三四五六七八九十]{1,3})\s*(?:项|个|条)?"
                    r"|(?:choose|select|pick)(?: goal)?\s+#?(\d{1,2})", re.I)
REWARD = re.compile(r"(?:给自己的奖励|我的奖励|奖励|reward)(?:是[：:]?|[：:])\s*(.+?)"
                    r"(?:[；;\n]\s*(?:完成成果|成果|outcome)[：:]\s*(.*))?", re.I | re.S)
PAGE = 8


def link(year):
    return f"/goals?year={year}#rewards"


def goal_label(year, quarter, title):
    return f"{year} Q{quarter} · {title}" if quarter else f"{year} · {title}"


async def menu(db, owner, year, en, offset=0):
    claimed = select(GoalReward.goal_id).where(GoalReward.goal_id == Goal.id).exists()
    stmt = (select(Goal).where(Goal.user_id == owner, Goal.year == year, Goal.status == GoalStatus.COMPLETED, ~claimed)
            .order_by(Goal.quarter, Goal.sort_order, Goal.title, Goal.id).offset(offset).limit(PAGE + 1))
    rows = list(await db.scalars(stmt))
    shelf = MessageLink(label="Open rewards" if en else "查看完成奖励", href=link(year))
    if not rows:
        message = (f"No more completed goals with an unclaimed reward for {year}." if en
                   else f"{year} 年没有更多待选奖励的已完成目标。")
        return MessageReply(status="answer", message=message, links=[shelf])
    lines = ["Choose a goal by number." if en else "想为哪个已完成的目标选份奖励？可以回复「第一项」。"]
    choices = []
    for index, goal in enumerate(rows[:PAGE], 1):
        lines.append(f"{index}. {goal_label(goal.year, goal.quarter, goal.title)}")
        choices.append({"id": str(goal.id), "title": goal.title, "quarter": goal.quarter})
    if len(rows) > PAGE:
        lines.append("Say “next page” for more." if en else "回复「下一页」继续查看。")
    reply = MessageReply(status="clarify", message="\n".join(lines), links=[shelf])
    reply._pending = dict(flow="reward_choices", en=en, year=year, offset=offset, choices=choices, more=len(rows) > PAGE)
    return reply


async def respond(db, owner, text, command, pending):
    key = text.strip().rstrip("。？！.?!")
    query = MENU.fullmatch(key) or MENU_EN.fullmatch(key) or COLLECTED.fullmatch(key) or COLLECTED_EN.fullmatch(key)
    if query:
        today = local_day(datetime.utcnow())
        year = int(query[1]) if query[1] and query[1].isdigit() else today.year - (query[1] == "去年")
        if query.re in (COLLECTED, COLLECTED_EN):
            en = query.re is COLLECTED_EN
            rows = await list_rewards(db, owner, year, limit=PAGE + 1)
            message = [f"{year} · " + ("Collected rewards" if en else "已收藏奖励")]
            message.extend(f"{row['day']} · {row['reward']} · {row['title']}" for row in rows[:PAGE])
            if not rows:
                message.append("None yet." if en else "暂无已收藏奖励。")
            elif len(rows) > PAGE:
                message.append("The rewards page shows the rest." if en else "完整列表可在目标页查看。")
            return MessageReply(status="answer", message="\n".join(message),
                                links=[MessageLink(label="Open rewards" if en else "查看完成奖励", href=link(year))])
        return await menu(db, owner, year, query.re is MENU_EN)
    if not pending or pending.get("flow") not in {"reward_choices", "choose_reward"}:
        return None
    if text.endswith(("?", "？")):
        return None
    en, year = pending["en"], pending["year"]
    if pending["flow"] == "reward_choices":
        if pending["more"] and key.casefold() in {"下一页", "next page"}:
            return await menu(db, owner, year, en, pending["offset"] + PAGE)
        choice = CHOICE.fullmatch(key)
        if not choice:
            return None
        index = number(choice[1] or choice[2])
        if not index or index > len(pending["choices"]):
            reply = MessageReply(status="clarify", message="Choose a number from the list." if en else "请选择列表中的序号。")
            reply._pending = pending
            return reply
        selected = pending["choices"][index - 1]
        label = goal_label(year, selected["quarter"], selected["title"])
        msg = (f"Goal: {label}. Reply “Reward: …” and optionally “; Outcome: …”." if en else
               f"已选「{label}」。回复「奖励：……」即可收藏，也可以在后面加上「；成果：……」。")
        reply = MessageReply(status="clarify", message=msg)
        token = str(command.client_message_id)
        reply._pending = dict(flow="choose_reward", goal=selected, year=year, en=en, origin=token, turn=token, head=token)
        return reply
    cancel = key.casefold() in {"取消", "算了", "cancel"}
    requested = REWARD.fullmatch(text)
    if not (requested or cancel):
        return None
    root = await conversation_drafts.current_root(db, owner, pending)
    if not root:
        return MessageReply(status="clarify", message="This reward selection has ended." if en else "这次奖励选取已经结束。")
    token = str(command.client_message_id)
    if cancel:
        conversation_drafts.advance(root, token, closed=True)
        return MessageReply(status="answer", message="Selection cancelled." if en else "已取消选取奖励。")
    reward, outcome = requested[1].strip(), (requested[2] or "").strip()
    if not reward or len(reward) > 160 or len(outcome) > 4000:
        reply = MessageReply(status="clarify", message="Use 1–160 characters for the reward and at most 4,000 for the outcome." if en
                             else "奖励名称可以写 1 至 160 字，成果最多 4000 字。")
        reply._pending = pending
        return reply
    selected = pending["goal"]
    goal = await reward_goal(db, owner, UUID(selected["id"]))
    if not goal or (goal.title, goal.year, goal.quarter, goal.status) != (selected["title"], year, selected["quarter"], GoalStatus.COMPLETED):
        conversation_drafts.advance(root, token, closed=True)
        return MessageReply(status="clarify", message="The goal or its completion status changed. Choose a goal again." if en
                            else "目标信息或完成状态已变化，请重新选择。")
    saved, created = await stage_reward(db, goal, RewardInput(reward=reward, outcome=outcome))
    conversation_drafts.advance(root, token, closed=True)
    verb = ("Collected" if created else "Already collected") if en else ("已收藏奖励" if created else "这个目标已收藏奖励")
    label = goal_label(goal.year, goal.quarter, goal.title)
    return MessageReply(status="saved" if created else "answer", message=f"{verb} · {saved['reward']} · {label}",
                        links=[MessageLink(label="Open rewards" if en else "查看完成奖励", href=link(year))])
