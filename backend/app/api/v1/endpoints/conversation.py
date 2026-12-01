from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.schemas.conversation import MessageHistory, MessageIn, MessageOut
from app.services import conversation

router = APIRouter()


@router.get("/messages", response_model=MessageHistory)
async def history(
    limit: int = Query(30, ge=1, le=100),
    before: int | None = Query(None, gt=0),
    after: int | None = Query(None, ge=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if before is not None and after is not None:
        raise HTTPException(422, "Choose one pagination direction")
    return await conversation.history(db, current_user.id, limit, before, after)


@router.post("/messages", response_model=MessageOut)
async def send(
    command: MessageIn,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await conversation.send(db, current_user, command)
