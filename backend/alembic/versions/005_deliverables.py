"""Add weekly/monthly deliverables without rewriting any existing tasks or logs."""
from alembic import op
import sqlalchemy as sa
from app.db.types import GUID

revision = "005_deliverables"
down_revision = "004_journal_availability"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("deliverables",
        sa.Column("task_id", GUID(), sa.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("parent_id", GUID(), sa.ForeignKey("tasks.id", ondelete="SET NULL")),
        sa.Column("plan_id", GUID(), sa.ForeignKey("time_logs.id", ondelete="SET NULL")),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("acceptance", sa.Text(), nullable=False),
        sa.Column("due_at", sa.DateTime()), sa.Column("progress_note", sa.Text()),
        sa.Column("next_step", sa.Text()), sa.Column("blocker", sa.Text()),
        sa.Column("next_followup_at", sa.DateTime()),
        sa.Column("followup_state", sa.String(16), nullable=False),
        sa.Column("followup_paused", sa.Boolean(), nullable=False),
        sa.Column("followup_explicit", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False))
    for column in ("parent_id", "period_start", "next_followup_at"):
        op.create_index(f"ix_deliverables_{column}", "deliverables", [column])
    op.create_table("deliverable_changes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", GUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("task_id", GUID(), sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("request_id", sa.String(128), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False), sa.Column("at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("user_id", "request_id"))
    op.create_index("ix_deliverable_changes_task_id", "deliverable_changes", ["task_id"])
    op.create_table("habit_cadences",
        sa.Column("goal_id", GUID(), sa.ForeignKey("goals.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("frequency", sa.Integer(), nullable=False), sa.Column("unit", sa.String(12), nullable=False))


def downgrade():
    op.drop_table("habit_cadences")
    op.drop_table("deliverable_changes")
    op.drop_table("deliverables")
