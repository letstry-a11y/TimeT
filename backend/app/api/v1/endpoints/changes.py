from fastapi import APIRouter, Depends, Response

from app.api.deps import get_current_user
from app.models.user import User
from app.services.changes import snapshot

router = APIRouter()


@router.get("")
async def account_changes(response: Response, user: User = Depends(get_current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    return snapshot(user.id)
