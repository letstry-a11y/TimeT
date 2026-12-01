"""Guard replies to a draft that may be open on more than one device."""
from uuid import UUID

from sqlalchemy import select

from app.models.conversation import ConversationMessage


async def current_root(db, user_id, draft):
    root = await db.scalar(select(ConversationMessage).where(
        ConversationMessage.user_id == user_id,
        ConversationMessage.client_message_id == UUID(draft["origin"]),
    ).execution_options(populate_existing=True))
    if root and root.pending and not root.pending.get("closed") and root.pending.get("head") == draft["turn"]:
        return root
    return None


def advance(root, token, *, closed=False):
    root.pending = {**root.pending, "head": token, "closed": closed}
