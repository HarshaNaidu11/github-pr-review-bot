"""Persist verified source evidence with review findings."""

from alembic import op
import sqlalchemy as sa


revision = "7c18eaa2f731"
down_revision = "993e2d5b15dd"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("findings", sa.Column("evidence", sa.String(500), nullable=False, server_default=""))


def downgrade():
    op.drop_column("findings", "evidence")
