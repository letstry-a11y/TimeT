"""Versioned review snapshots shared by chat and the journal API."""
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import select

from app.crud.timelog import to_naive_utc
from app.models.journal import ReviewSnapshot
from app.schemas.journal import ArchiveInput
from app.services.journal import period_window
from app.services.reviews import build_review


async def latest_version(db, user_id, kind, start):
    return await db.scalar(select(ReviewSnapshot).where(
        ReviewSnapshot.user_id == user_id, ReviewSnapshot.kind == kind,
        ReviewSnapshot.period_start == start).order_by(ReviewSnapshot.version.desc()).limit(1))


async def stage_archive(db, user_id, body: ArchiveInput):
    """Stage only the exact preview the user saw. The caller owns the transaction."""
    start, _ = period_window(body.kind, body.anchor)
    latest = await latest_version(db, user_id, body.kind, start)
    if latest and (latest.snapshot["fingerprint"], latest.reflection, latest.next_step) == (
        body.fingerprint, body.reflection, body.next_step
    ):
        return latest
    if (latest.version if latest else 0) != body.base_version:
        raise HTTPException(409, "A newer version exists. Refresh before saving.")
    cutoff = to_naive_utc(body.evaluated_at)
    if cutoff > datetime.utcnow():
        raise HTTPException(422, "The preview time is in the future")
    # Use the same instant for both reads. In a partial period even an unchanged
    # previous-period interval can gain minutes between opening and saving.
    report = await build_review(db, user_id, body.kind, body.anchor, now=cutoff)
    if report["fingerprint"] != body.fingerprint:
        raise HTTPException(409, "The underlying records changed. Refresh before saving.")
    row = ReviewSnapshot(user_id=user_id, kind=body.kind, period_start=start, version=body.base_version + 1,
                         snapshot=report, reflection=body.reflection, next_step=body.next_step)
    db.add(row)
    await db.flush()
    return row
