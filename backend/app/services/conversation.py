"""Own the transaction for a chat turn, its domain operation, and its receipt."""
import hashlib
import re
from datetime import datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import ConversationMessage
from app.models.codex import CodexBinding, CodexMessage
from app.models.journal import DailyActivity
from app.models.knowledge import KnowledgeNode
from app.models.time_log import TimeLog
from app.schemas.conversation import MessageHistory, MessageIn, MessageOut, MessageReply
from app.services import conversation_book_history, conversation_english, conversation_goal_knowledge, conversation_goals, conversation_knowledge, conversation_reflection, conversation_reviews, conversation_rewards, conversation_time, knowledge
from app.services import conversation_recall
from app.services.journal import lock_journal_user


async def history(db: AsyncSession, user_id: UUID, limit: int, before: int | None,
                  after: int | None = None) -> MessageHistory:
    stmt = select(ConversationMessage).where(ConversationMessage.user_id == user_id)
    if before is not None:
        stmt = stmt.where(ConversationMessage.id < before)
    if after is not None:
        stmt = stmt.where(ConversationMessage.id > after)
    order = ConversationMessage.id.asc() if after is not None else ConversationMessage.id.desc()
    rows = (await db.scalars(stmt.order_by(order).limit(limit + 1))).all()
    page = rows[:limit] if after is not None else reversed(rows[:limit])
    return MessageHistory(items=[MessageOut.model_validate(r) for r in page], has_more=len(rows) > limit)


def recent_reference(previous):
    # An unqualified follow-up only points to a recent, immediately preceding turn.
    if previous and previous.created_at > datetime.utcnow() - timedelta(hours=12):
        return MessageReply.model_validate(previous.reply)
    return None


async def remember_revision(db, user_id, reply):
    if reply._pending or not (reply.context_node_id or reply.context_source_type == "timelog"):
        return reply
    reference = {"flow": "reference"}
    if reply.context_node_id:
        reference["node_version"] = await db.scalar(select(KnowledgeNode.version).where(
            KnowledgeNode.user_id == user_id, KnowledgeNode.id == reply.context_node_id))
    if reply.context_source_type == "timelog":
        stamp = await db.scalar(select(TimeLog.updated_at).where(
            TimeLog.user_id == user_id, TimeLog.id == reply.context_source_id))
        reference["time_updated"] = stamp.isoformat() if stamp else None
    reply._pending = reference
    return reply


async def changed_reference(db, user_id, text, command, recent, pending, context):
    if not recent or not pending or pending.get("flow") != "reference":
        return None
    if (pending.get("time_updated") and (not command.context_source_id or command.context_source_id == recent.context_source_id) and
            re.match(r"^(?:更正|把(?:这条|刚才的)(?:时间|记录)|(?:这项)?计划.*完成|已?完成|已经完成|按计划完成|做完)", text)):
        row = await db.scalar(select(TimeLog).where(TimeLog.user_id == user_id, TimeLog.id == recent.context_source_id))
        if row and row.updated_at.isoformat() != pending["time_updated"]:
            start = conversation_time.local_clock(row.start_time)
            end = conversation_time.local_clock(row.end_time) if row.end_time else "进行中"
            return conversation_time.receipt(row, f"这条记录已经更新。当前时段是 {start}–{end}，请核对后再操作。", "clarify")
    if (context and context.id == recent.context_node_id and pending.get("node_version") and
            context.version != pending["node_version"] and re.match(
                r"^(?:把|将|归档|恢复|mark\s|unlink|解除)", text, re.I)):
        msg = ("This item has changed. Review the current version before editing." if conversation_english.is_english(text)
               else f"「{context.title}」已经更新。请查看当前版本，再发送修改指令。")
        return MessageReply(status="clarify", message=msg, links=[conversation_knowledge.node_link(context)],
                            context_node_id=context.id)
    return None


async def interpret(db, user_id, command, previous):
    text = re.sub(r"^(?:请你|请帮我|帮我|请)\s*", "", command.text, count=1).strip()
    recent = recent_reference(previous)
    pending = previous.pending if recent else None
    if command.reply_to_id and recent:
        mismatched_node = command.context_node_id and recent.context_node_id and command.context_node_id != recent.context_node_id
        mismatched_source = (command.context_source_id and recent.context_source_id and
                             (command.context_source_type, command.context_source_id) !=
                             (recent.context_source_type, recent.context_source_id))
        if mismatched_node or mismatched_source:
            msg = ("The selected item differs from the turn you replied to. Select the intended item again."
                   if conversation_english.is_english(text) else "当前所选条目与回复引用不同。请重新选中要操作的条目。")
            return MessageReply(status="clarify", message=msg)
    books = await conversation_book_history.respond(db, user_id, text, command, pending)
    if books is not None:
        return await remember_revision(db, user_id, books)
    if (pending and pending.get("flow") == "reflection"
            and text.strip().rstrip("。.!！").casefold() in conversation_reflection.CANCEL):
        return await conversation_reflection.continue_draft(db, user_id, command, pending, "cancel")
    if not pending or pending.get("flow") != "reflection":
        is_reflection = text.strip().rstrip("。.!！?？").casefold() in conversation_reflection.START
        command = await conversation_knowledge.capture_context(db, user_id, command, recent, text, is_reflection)
    node_id = command.context_node_id
    if (not node_id and not command.context_source_id and recent and
            re.match(r"^(?:(?:把|在|给|将|查看|打开|归档|恢复)?(?:这里|这个主题|这本书|当前主题|当前书籍|这个条目|当前条目|这条心得|这个分支)"
                     r"|(?:mark|show|rename|restore|archive)\s+this\s+(?:book|topic|lesson|item))", text, re.I)):
        node_id = recent.context_node_id
    context = await knowledge.get_node(db, user_id, node_id) if node_id else None
    stale = await changed_reference(db, user_id, text, command, recent, pending, context)
    if stale is not None:
        return await remember_revision(db, user_id, stale)
    # A citation whose original was deleted remains removable by its owner.
    if command.context_source_id and not conversation_knowledge.unlink_request(text):
        source_cls = TimeLog if command.context_source_type == "timelog" else DailyActivity
        if not await db.scalar(select(source_cls.id).where(
            source_cls.id == command.context_source_id, source_cls.user_id == user_id
        )):
            message = ("The selected source is unavailable. Open one of your own records first."
                       if conversation_english.is_english(text) else "找不到这条来源记录。请重新打开你自己的时间记录。")
            return MessageReply(status="clarify", message=message)
    reply = await conversation_rewards.respond(db, user_id, text, command, pending)
    if reply is None:
        reply = await conversation_goal_knowledge.respond(db, user_id, text, pending)
    if reply is None:
        reply = await conversation_reviews.respond(db, user_id, text, command, pending)
    if reply is None:
        reply = await conversation_recall.respond(db, user_id, text, pending, context)
    if reply is None:
        reply = await conversation_reflection.respond(db, user_id, text, command, recent, pending)
    if reply is None:
        reply = await conversation_english.respond(db, user_id, text, command, context)
    if reply is None:
        reply = await conversation_knowledge.respond(db, user_id, text, command, context, pending)
    if reply is None:
        reply = await conversation_time.respond(db, user_id, text, command, recent, pending, context)
    if reply is None:
        reply = await conversation_goals.respond(db, user_id, text, command, pending)
    if reply is None:
        reply = await conversation_reflection.respond(db, user_id, text, command, recent, pending, fallback=True)
    if reply is not None:
        return await remember_revision(db, user_id, reply)
    if conversation_english.is_english(text):
        return MessageReply(status="clarify", message="What would you like to keep? Try “Show today's records”, "
                            "“Show my bookshelf”, “Create a topic: System design” or “Save a lesson: …”.")
    return MessageReply(status="clarify", message="这条消息里，你想保存哪件事？可以说「建立主题 系统设计」、"
                        "「记一条经验：……」、「记录 08:00–08:45 阅读」或「查看今天的记录」。")


async def send(db, user, command: MessageIn) -> MessageOut:
    user_id = user.id
    explicit_reference = "reply_to_id" in command.model_fields_set
    excluded = {"client_message_id"} if explicit_reference else {"client_message_id", "reply_to_id"}
    fingerprint = hashlib.sha256(command.model_dump_json(exclude=excluded).encode()).hexdigest()
    try:
        await lock_journal_user(db, user_id)
        existing = await db.scalar(select(ConversationMessage).where(
            ConversationMessage.user_id == user_id, ConversationMessage.client_message_id == command.client_message_id))
        if existing:
            if existing.fingerprint != fingerprint:
                raise HTTPException(409, "This message ID was already used with different text or context")
            result = MessageOut.model_validate(existing)
            await db.commit()
            return result

        if await db.get(CodexBinding, user_id) or await db.scalar(select(CodexMessage.id).where(
            CodexMessage.user_id == user_id, CodexMessage.client_message_id == command.client_message_id
        )):
            raise HTTPException(409, "这条对话已连接 Codex，请刷新聊天入口。")

        preceding = select(ConversationMessage).where(ConversationMessage.user_id == user_id)
        if command.reply_to_id is not None:
            preceding = preceding.where(ConversationMessage.id == command.reply_to_id)
        previous = (None if explicit_reference and command.reply_to_id is None else
                    await db.scalar(preceding.order_by(ConversationMessage.id.desc()).limit(1)))
        try:
            # Some established time services commit while recalculating totals. Bind them to
            # savepoints on THIS connection, keeping every write inside the receipt transaction.
            async with db.begin_nested():
                async with AsyncSession(bind=await db.connection(), join_transaction_mode="create_savepoint",
                                        expire_on_commit=False) as work:
                    if command.reply_to_id is not None and not recent_reference(previous):
                        msg = ("This earlier turn is unavailable or has expired. Select the item again."
                               if conversation_english.is_english(command.text) else "这条对话引用不可用或已过期。请重新选择目标或记录。")
                        reply = MessageReply(status="clarify", message=msg)
                    else:
                        reply = await interpret(work, user_id, command, previous)
                    await work.commit()
        except conversation_time.BatchClarification as error:
            reply = error.reply
        except HTTPException as error:
            if error.status_code not in (400, 404, 409, 422):
                raise
            message = {
                "This interval already contains an entry or plan": "该时段与已有记录或计划重叠。请先核对起止时间。",
                "Only completed time records can be linked": "这条记录还没有确认完成。请选择已完成的原始记录。",
                "Knowledge node not found": "找不到这个知识条目。请重新选择一个主题或一本书。",
                "Source record not found": "找不到这条来源记录。请重新选择一条已完成记录。",
                "Restore this node before editing it": "这个知识条目已归档，请先恢复再修改。",
                "Restore the parent before filing an item under it": "所选分支已归档，请选择一个可用主题。",
                "Move or archive active children first": "此分支还有活动子条目。请先移动或归档这些子条目。",
                "Moving this topic would create a cycle": "请选择此主题及其子分支以外的位置。",
            }.get(str(error.detail), "这次操作没有保存。请核对所选记录、层级和时段后重试。")
            if conversation_english.is_english(command.text):
                message = ("Choose a completed time record as the source." if error.detail == "Only completed time records can be linked"
                           else "This change was not saved. Check the selected item and its source, then try again.")
            reply = MessageReply(status="clarify", message=message)

        item = ConversationMessage(user_id=user_id, client_message_id=command.client_message_id,
                                   fingerprint=fingerprint, text=command.text, reply=reply.model_dump(mode="json"),
                                   pending=reply._pending)
        db.add(item)
        await db.flush()
        result = MessageOut.model_validate(item)
        await db.commit()
        return result
    except Exception:
        await db.rollback()
        raise
