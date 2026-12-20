"""Support configurable fee categories and their amounts."""
from alembic import op
import sqlalchemy as sa

revision = "0007_fee_categories"
down_revision = "0006_academic_calendars"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("fee_categories", sa.Column("code", sa.String(32), primary_key=True),
                    sa.Column("label", sa.String(40), nullable=False), sa.Column("active", sa.Boolean(), nullable=False))
    for field in ("custom_charges", "custom_paid"):
        op.add_column("fees", sa.Column(field, sa.JSON(), nullable=False, server_default=sa.text("'{}'")))


def downgrade():
    raise RuntimeError("Restore a verified backup to revert fee categories")
