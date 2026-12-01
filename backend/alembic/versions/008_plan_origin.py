"""Preserve the interval originally agreed for a plan."""
from alembic import op
import sqlalchemy as sa

from app.db.types import GUID

revision = "008_plan_origin"
down_revision = "007_conversation"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "time_log_plan_origins",
        sa.Column("log_id", GUID(), sa.ForeignKey("time_logs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("start_time", sa.DateTime()),
        sa.Column("end_time", sa.DateTime()),
        if_not_exists=True,
    )


def downgrade():
    op.drop_table("time_log_plan_origins")
