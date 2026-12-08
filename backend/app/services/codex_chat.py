"""A message is reserved locally before the only attempt to dispatch it."""
import re
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.codex import CodexBinding, CodexMessage
from app.models.conversation import ConversationMessage
from app.models.journal import DailyActivity
from app.models.time_log import TimeLog, TimeLogStatus, TimeLogType
from app.schemas.codex import Binding, BindingState, Choice, Choices, NativeHistory, NativeMessage, Turn
from app.schemas.conversation import MessageLink
from app.services import codex_transport as bridge
from app.services.journal import local_day, lock_journal_user

OFFLINE = "本机 Codex 未连接。请保留草稿，连接后手动发送。"
INBOX_UNAVAILABLE = "Mac 的聊天发件目录暂时不可写。"
CHANGED = "聊天绑定已变更，请刷新后确认发送目标。"
UNKNOWN = "暂时无法确认投递结果，请查看原聊天。"
FAILED = "这次请求未完成，请查看原聊天。"
UUID_PATTERN = r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}"
RECORD = re.compile(rf"#log-({UUID_PATTERN})(?![a-zA-Z0-9-])")
TODAY_REFERENCE = rf"\[查看今日\]\(https://time\.trackinbal\.win/dashboard#(log|entry)-({UUID_PATTERN})\)"
TODAY_RECEIPT = re.compile(rf"(?P<label>已记录|已保存计划)[。.]?(?:\s*{TODAY_REFERENCE}){{1,20}}")


def require_configured(owner):
    if not bridge.configured(owner):
        raise HTTPException(403, "该账户未启用本机 Codex 连接。")


async def projects(owner):
    require_configured(owner)
    try:
        return (await bridge.catalog()).projects
    except bridge.BridgeInboxUnavailable:
        raise HTTPException(503, {"code": "inbox_unavailable", "message": INBOX_UNAVAILABLE}) from None
    except (bridge.BridgeOffline, bridge.BridgeRejected, bridge.BridgeUnknown):
        raise HTTPException(503, OFFLINE) from None


def unique_target(items, target):
    found = [item for item in items if item.id == target]
    if len(found) != 1:
        raise HTTPException(404, "找不到指定的 Codex 项目或聊天。")
    return found[0]


def choices(items):
    return Choices(items=[Choice(id=item.id, name=item.title) for item in items])


async def binding_state(db, owner):
    binding = await db.get(CodexBinding, owner)
    enabled = bridge.configured(owner)
    host_online = online = False
    reason = None
    if enabled:
        try:
            catalog = await bridge.catalog()
            host_online = True
            online = (not binding or any(project.id == binding.project_id and
                      any(thread.id == binding.thread_id for thread in project.threads) for project in catalog.projects))
        except bridge.BridgeInboxUnavailable:
            host_online = True
            reason = "inbox_unavailable"
        except (bridge.BridgeOffline, bridge.BridgeRejected, bridge.BridgeUnknown):
            pass
    return BindingState(enabled=enabled, host_online=host_online, online=online, unavailable_reason=reason,
                        binding=Binding.model_validate(binding) if binding else None)


async def current_binding(db, owner, expected):
    binding = await db.get(CodexBinding, owner, populate_existing=True)
    if (binding.id if binding else None) != expected:
        raise HTTPException(409, CHANGED)
    return binding


async def selected_target(db, owner, binding_id, target):
    home = await current_binding(db, owner, binding_id)
    if not home:
        raise HTTPException(409, CHANGED)
    if target is None:
        return Binding.model_validate(home)
    project = unique_target(await projects(owner), target.project_id)
    thread = unique_target(project.threads, target.thread_id)
    return Binding(id=home.id, project_id=project.id, project_name=project.title,
                   thread_id=thread.id, thread_name=thread.title)


async def choose(db, owner, command):
    project = unique_target(await projects(owner), command.project_id)
    thread = unique_target(project.threads, command.thread_id)
    await lock_journal_user(db, owner)
    binding = await current_binding(db, owner, command.expected_binding_id)
    if not binding:
        binding = CodexBinding(user_id=owner)
        db.add(binding)
    if (binding.project_id, binding.thread_id) != (project.id, thread.id):
        binding.id = uuid4()
    binding.project_id, binding.project_name = project.id, project.title
    binding.thread_id, binding.thread_name = thread.id, thread.title
    await db.commit()
    return BindingState(enabled=True, host_online=True, online=True, binding=Binding.model_validate(binding))


async def unbind(db, owner, expected):
    await lock_journal_user(db, owner)
    binding = await current_binding(db, owner, expected)
    await db.delete(binding)
    await db.commit()
    return await binding_state(db, owner)


async def find_message(db, owner, client_id):
    return await db.scalar(select(CodexMessage).where(
        CodexMessage.user_id == owner, CodexMessage.client_message_id == client_id))


def today_link():
    return MessageLink(label="查看今日", href="/dashboard")


def finished(log):
    return not log.is_running and log.end_time is not None and (
        log.log_type != TimeLogType.PLANNED or log.status == TimeLogStatus.COMPLETED)


def pending_plan(log):
    return (log.log_type == TimeLogType.PLANNED and log.status in (None, TimeLogStatus.PENDING)
            and not log.is_running and log.end_time is not None)


async def verified_today_receipt(db, owner, text):
    match = TODAY_RECEIPT.fullmatch(text.strip())
    if not match:
        return None
    references = {(kind, UUID(value)) for kind, value in re.findall(TODAY_REFERENCE, text)}
    logs = {value for kind, value in references if kind == "log"}
    plan_receipt = match["label"] == "已保存计划"
    if plan_receipt and len(logs) != len(references):
        return None
    if logs:
        rows = await db.scalars(select(TimeLog).where(TimeLog.user_id == owner, TimeLog.id.in_(logs)))
        qualifies = pending_plan if plan_receipt else finished
        if logs != {row.id for row in rows if qualifies(row)}:
            return None
    activities = {value for kind, value in references if kind == "entry"}
    if activities:
        ids = await db.scalars(select(DailyActivity.id).where(
            DailyActivity.user_id == owner, DailyActivity.id.in_(activities)))
        if activities != set(ids):
            return None
    return match["label"]


async def as_turn(db, row):
    turn = Turn.model_validate(row)
    # A model's prose alone cannot prove a record exists. Derive links from the
    # authenticated database and never expose an arbitrary URL from the bridge.
    if row.status == "completed" and row.reply:
        label = await verified_today_receipt(db, row.user_id, row.reply)
        if label:
            turn.reply, turn.links = label, [today_link()]
            return turn
        ids = list(dict.fromkeys(UUID(match) for match in RECORD.findall(row.reply)))[:20]
        if ids:
            logs = (await db.scalars(select(TimeLog).where(TimeLog.user_id == row.user_id, TimeLog.id.in_(ids)))).all()
            if not TODAY_RECEIPT.fullmatch(row.reply.strip()) and len(logs) == len(ids) and all(
                    (finished(log) or pending_plan(log)) and log.created_at >= row.created_at for log in logs):
                # Legacy replies may also contain a question or a partial failure.
                # Preserve their wording; explicit save receipts above can be compacted.
                turn.links = [today_link()]
                return turn
            indexed = {log.id: log for log in logs}
            for log_id in ids:
                log = indexed.get(log_id)
                if log:
                    actual = finished(log)
                    parts = ["已记录"] if actual and log.created_at >= row.created_at else []
                    if log.note:
                        parts.append(log.note)
                    if actual and log.duration_minutes is not None:
                        parts.append(f"{float(log.duration_minutes):g} 分钟")
                    parts.append("查看记录")
                    turn.links.append(MessageLink(label=" · ".join(parts), href=f"/tracker?day={local_day(log.start_time)}#log-{log.id}"))
    return turn


async def apply_status(db, row, status, reply=None, error=None):
    # A delayed status poll must never replace a committed final reply.
    if (row.status, row.reply, row.error) != (status, reply, error):
        await db.execute(update(CodexMessage).where(CodexMessage.id == row.id,
                         CodexMessage.status.in_(("pending", "unknown"))).values(status=status, reply=reply, error=error))
    await db.commit()
    latest = await db.get(CodexMessage, row.id, populate_existing=True)
    if latest is None:
        raise HTTPException(404, "没有这条发送记录。")
    return await as_turn(db, latest)


async def accept_receipt(db, row, receipt):
    if (receipt.request_id, receipt.project_id, receipt.thread_id) != (row.request_id, row.project_id, row.thread_id):
        return await apply_status(db, row, "unknown", error=UNKNOWN)
    if receipt.status == "completed":
        if receipt.reply is None or not receipt.turn_id:
            return await apply_status(db, row, "unknown", error=UNKNOWN)
        return await apply_status(db, row, "completed", reply=receipt.reply)
    if receipt.status == "failed":
        return await apply_status(db, row, "failed", error=FAILED)
    if receipt.status == "uncertain":
        return await apply_status(db, row, "unknown", error=UNKNOWN)
    pending_detail = "awaiting_desktop" if receipt.error == "awaiting_desktop" else None
    return await apply_status(db, row, "pending", error=pending_detail)


async def poll(db, owner, client_id, binding_id=None, target=None):
    require_configured(owner)
    row = await find_message(db, owner, client_id)
    binding = (await selected_target(db, owner, binding_id, target) if binding_id is not None
               else await db.get(CodexBinding, owner))
    if not binding or not row or (row.project_id, row.thread_id) != (binding.project_id, binding.thread_id):
        raise HTTPException(404, "没有这条发送记录。")
    turn = await resolve_status(db, row)
    turn.binding_id = binding.id
    return turn


async def resolve_status(db, row):
    if row.status in {"completed", "failed"}:
        return await as_turn(db, row)
    try:
        receipt = await bridge.read(row)
    except (bridge.BridgeOffline, bridge.BridgeRejected, bridge.BridgeUnknown):
        # A read can arrive before the first POST reaches the Mac.
        if row.status == "pending" and row.created_at < datetime.utcnow() - timedelta(seconds=30):
            return await apply_status(db, row, "unknown", error=UNKNOWN)
        return await as_turn(db, row)
    return await accept_receipt(db, row, receipt)


async def send(db: AsyncSession, owner, command):
    require_configured(owner)
    await lock_journal_user(db, owner)
    binding = await selected_target(db, owner, command.binding_id, command.target)
    row = await find_message(db, owner, command.client_message_id)
    if row:
        if (row.binding_id, row.project_id, row.thread_id, row.text) != (binding.id, binding.project_id, binding.thread_id, command.text):
            raise HTTPException(409, "这个消息编号已用于其他内容或聊天。")
        await db.commit()
        return await resolve_status(db, row)
    if await db.scalar(select(ConversationMessage.id).where(ConversationMessage.user_id == owner,
                       ConversationMessage.client_message_id == command.client_message_id)):
        raise HTTPException(409, "这个消息编号已用于时间管家。")
    row = CodexMessage(user_id=owner, binding_id=binding.id, project_id=binding.project_id,
                       thread_id=binding.thread_id, client_message_id=command.client_message_id, text=command.text)
    db.add(row)
    await db.commit()
    try:
        receipt = await bridge.send(row)
    except bridge.BridgeOffline as exc:
        # No connection or explicit 'not queued': a future deliberate send is safe.
        await db.delete(row)
        await db.commit()
        if isinstance(exc, bridge.BridgeInboxUnavailable):
            raise HTTPException(503, {"code": "inbox_unavailable", "message": INBOX_UNAVAILABLE}) from None
        raise HTTPException(503, {"code": "codex_offline", "message": OFFLINE}) from None
    except bridge.BridgeRejected:
        return await apply_status(db, row, "failed", error=FAILED)
    except bridge.BridgeUnknown:
        return await apply_status(db, row, "unknown", error=UNKNOWN)
    return await accept_receipt(db, row, receipt)


async def history(db, owner, binding_id, limit, target=None):
    require_configured(owner)
    binding = await selected_target(db, owner, binding_id, target)
    rows = (await db.scalars(select(CodexMessage).where(
        CodexMessage.user_id == owner, CodexMessage.project_id == binding.project_id,
        CodexMessage.thread_id == binding.thread_id).order_by(CodexMessage.id.desc()).limit(limit))).all()
    turns = [await as_turn(db, row) for row in reversed(rows)]
    # The public binding ID identifies the current selection, even when reopening
    # an earlier web turn from the same project and same Codex thread.
    for turn in turns:
        turn.binding_id = binding_id
    return turns


async def native_history(db, owner, binding_id, target):
    require_configured(owner)
    binding = await selected_target(db, owner, binding_id, target)
    try:
        result = await bridge.recent(binding.project_id, binding.thread_id)
    except bridge.BridgeRejected as exc:
        raise HTTPException(exc.status, "无法读取此聊天。") from None
    except (bridge.BridgeOffline, bridge.BridgeUnknown):
        raise HTTPException(503, "暂时无法读取本机聊天。") from None
    request_ids = {item.request_id for item in result.items if item.request_id}
    lookup = {}
    if request_ids:
        lookup = dict((await db.execute(select(CodexMessage.request_id, CodexMessage.client_message_id).where(
            CodexMessage.user_id == owner, CodexMessage.project_id == binding.project_id,
            CodexMessage.thread_id == binding.thread_id, CodexMessage.request_id.in_(request_ids)))).all())
    items = []
    for item in result.items:
        message = NativeMessage(role=item.role, text=item.text, turn_id=item.turn_id,
                                client_message_id=lookup.get(item.request_id))
        if item.role == "assistant":
            label = await verified_today_receipt(db, owner, item.text)
            if label:
                message.text, message.links = label, [today_link()]
        items.append(message)
    return NativeHistory(status=result.status, items=items)
