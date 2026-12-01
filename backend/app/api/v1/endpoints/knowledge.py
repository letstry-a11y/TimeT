"""Topics, books, reflections, and citations in the authenticated user's knowledge tree."""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.schemas.journal import Anchor
from app.schemas.knowledge import ArchiveFilter, BookStatus, Kind, KnowledgeSummary, KnowledgeView, KnowledgeWrite, PeriodBasis, SourceType, SourceView
from app.services import knowledge
from app.services.knowledge_export import export_markdown

router = APIRouter()
Offset = Annotated[int, Query(ge=0)]
PageSize = Annotated[int, Query(ge=1, le=100)]
Session = Annotated[AsyncSession, Depends(get_db)]
Owner = Annotated[User, Depends(get_current_user)]


@router.get("/nodes", response_model=list[KnowledgeView | KnowledgeSummary])
async def nodes(db: Session, user: Owner, kind: Kind | None = None,
                q: Annotated[str | None, Query(max_length=300)] = None,
                book_status: BookStatus | None = None,
                view: Literal["full", "summary"] = "full",
                parent_id: UUID | None = None, roots_only: bool = False, inbox: bool = False,
                archived: ArchiveFilter = "active", source_type: SourceType | None = None,
                source_id: UUID | None = None, goal_id: UUID | None = None, period_basis: PeriodBasis | None = None,
                from_day: Anchor | None = None, to_day: Anchor | None = None, skip: Offset = 0, limit: PageSize = 100):
    """Filter by source or goal. Period filters return books and insights, by Beijing registration or original start day.

    Supply both inclusive dates with period_basis. Source period and goal filters must match the same confirmed record.
    """
    return await knowledge.list_nodes(db, user.id, kind=kind, q=q, book_status=book_status, parent_id=parent_id,
                                      roots_only=roots_only, inbox=inbox, archived=archived,
                                      source_type=source_type, source_id=source_id, goal_id=goal_id,
                                      period_basis=period_basis, from_day=from_day, to_day=to_day,
                                      skip=skip, limit=limit, summary=view == "summary")


@router.get("/nodes/{node_id}", response_model=KnowledgeView)
async def node(node_id: UUID, db: Session, user: Owner):
    return await knowledge.get_node(db, user.id, node_id)


@router.get("/sources", response_model=list[SourceView])
async def source_candidates(db: Session, user: Owner, from_day: Anchor | None = None, to_day: Anchor | None = None,
                            unlinked: bool = True, source_type: SourceType | None = None,
                            skip: Offset = 0, limit: Annotated[int, Query(ge=1, le=50)] = 10):
    """Find actual records by Beijing start day. By default show the last 7 days of uncited records."""
    return await knowledge.list_source_candidates(db, user.id, from_day=from_day, to_day=to_day,
                                                   unlinked=unlinked, source_type=source_type, skip=skip, limit=limit)


@router.get("/sources/{source_type}/{source_id}", response_model=SourceView)
async def source_record(source_type: SourceType, source_id: UUID, db: Session, user: Owner):
    """Read a confirmed original, even if it is not yet linked to any knowledge."""
    return await knowledge.get_source(db, user.id, source_type, source_id)


async def _persist(db, operation):
    try:
        result = await operation
        await db.commit()
        return result
    except HTTPException:
        await db.rollback()
        raise
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "Knowledge changed; reload before retrying") from None


@router.put("/nodes/{node_id}", response_model=KnowledgeView)
async def write_node(node_id: UUID, body: KnowledgeWrite, db: Session, user: Owner):
    """Create with a client UUID and version 0. For edits send changed fields and expected_version."""
    return await _persist(db, knowledge.put_node(db, user.id, node_id, body))


@router.get("/nodes/{node_id}/sources", response_model=list[SourceView])
async def sources(node_id: UUID, db: Session, user: Owner, skip: Offset = 0, limit: PageSize = 100):
    return await knowledge.list_sources(db, user.id, node_id, skip=skip, limit=limit)


@router.put("/nodes/{node_id}/sources/{source_type}/{source_id}", response_model=KnowledgeView)
async def attach_source(node_id: UUID, source_type: SourceType, source_id: UUID, db: Session, user: Owner,
                        expected_version: Annotated[int | None, Query(ge=1)] = None):
    """Link one confirmed record. Replaying the same link preserves the version and original time entry."""
    return await _persist(db, knowledge.add_source(db, user.id, node_id, source_type, source_id, expected_version=expected_version))


@router.delete("/nodes/{node_id}/sources/{source_type}/{source_id}", response_model=KnowledgeView)
async def detach_source(node_id: UUID, source_type: SourceType, source_id: UUID, db: Session, user: Owner,
                        expected_version: Annotated[int, Query(ge=1)]):
    """Remove one citation from an active node. Preserve the knowledge and the original time record."""
    return await _persist(db, knowledge.remove_source(db, user.id, node_id, source_type, source_id,
                                                      expected_version=expected_version))


@router.get("/nodes/{node_id}/export", response_class=StreamingResponse,
            responses={200: {"content": {"text/markdown": {}}}})
async def export(node_id: UUID, db: Session, user: Owner, scope: Literal["node", "branch"] = "node"):
    """Download a single entry or its entire branch with confirmed journal links and local times."""
    document = await export_markdown(db, user.id, node_id, branch=scope == "branch")
    return StreamingResponse(document.chunks(node_id), media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="knowledge-{node_id}.md"',
                                      "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
                             background=BackgroundTask(document.content.close))
