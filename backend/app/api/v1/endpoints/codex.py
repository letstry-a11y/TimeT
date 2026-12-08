from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.schemas.codex import Binding, BindingState, ChatTarget, NativeHistory, TargetID, Choices, Selection, SendMessage, Turn, Turns
from app.services import codex_chat

router = APIRouter()


async def web_account(request: Request, user: User = Depends(get_current_user)) -> UUID:
    # The existing time-tracking integration key is not a desktop control credential.
    if request.headers.get("X-API-Key") or not request.headers.get("Authorization"):
        raise HTTPException(403, "请使用个人账户登录后连接 Codex。")
    return user.id


@router.get("/binding", response_model=BindingState)
async def state(db: AsyncSession = Depends(get_db), owner: UUID = Depends(web_account)):
    return await codex_chat.binding_state(db, owner)


@router.get("/projects", response_model=Choices)
async def projects(owner: UUID = Depends(web_account)):
    return codex_chat.choices(await codex_chat.projects(owner))


@router.get("/projects/{project_id}/threads", response_model=Choices)
async def threads(project_id: str, owner: UUID = Depends(web_account)):
    project = codex_chat.unique_target(await codex_chat.projects(owner), project_id)
    return codex_chat.choices(project.threads)


def optional_target(project_id: TargetID | None = None, thread_id: TargetID | None = None):
    if (project_id is None) != (thread_id is None):
        raise HTTPException(422, "请同时指定项目和聊天。")
    return ChatTarget(project_id=project_id, thread_id=thread_id) if project_id else None


@router.post("/preview", response_model=Binding)
async def preview(command: Selection, db: AsyncSession = Depends(get_db), owner: UUID = Depends(web_account)):
    codex_chat.require_configured(owner)
    return await codex_chat.selected_target(db, owner, command.expected_binding_id, command)


@router.get("/history", response_model=NativeHistory)
async def native_history(binding_id: UUID, target=Depends(optional_target),
                         db: AsyncSession = Depends(get_db), owner: UUID = Depends(web_account)):
    return await codex_chat.native_history(db, owner, binding_id, target)


@router.put("/binding", response_model=BindingState)
async def choose(command: Selection, db: AsyncSession = Depends(get_db), owner: UUID = Depends(web_account)):
    return await codex_chat.choose(db, owner, command)


@router.delete("/binding", response_model=BindingState)
async def unbind(expected_binding_id: UUID, db: AsyncSession = Depends(get_db), owner: UUID = Depends(web_account)):
    return await codex_chat.unbind(db, owner, expected_binding_id)


@router.post("/messages", response_model=Turn)
async def send(command: SendMessage, db: AsyncSession = Depends(get_db), owner: UUID = Depends(web_account)):
    return await codex_chat.send(db, owner, command)


@router.get("/messages", response_model=Turns)
async def history(binding_id: UUID, limit: int = Query(50, ge=1, le=100), target=Depends(optional_target),
                  db: AsyncSession = Depends(get_db), owner: UUID = Depends(web_account)):
    return Turns(items=await codex_chat.history(db, owner, binding_id, limit, target))


@router.get("/messages/{client_message_id}", response_model=Turn)
async def poll(client_message_id: UUID, binding_id: UUID | None = None, target=Depends(optional_target),
               db: AsyncSession = Depends(get_db), owner: UUID = Depends(web_account)):
    if target and not binding_id:
        raise HTTPException(422, "缺少主聊天版本。")
    return await codex_chat.poll(db, owner, client_message_id, binding_id, target)
