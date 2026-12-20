"""Store independently editable academic calendars for each year."""
from alembic import op
import sqlalchemy as sa

revision = "0006_academic_calendars"
down_revision = "0005_security"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("academic_calendars",
        sa.Column("academic_year", sa.Integer(), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("terms", sa.JSON(), nullable=False),
        sa.CheckConstraint("academic_year BETWEEN 2000 AND 2200", name="ck_calendar_year"),
        sa.CheckConstraint("revision >= 1", name="ck_calendar_revision"))


def downgrade():
    raise RuntimeError("Restore a verified backup to revert calendar schema")
