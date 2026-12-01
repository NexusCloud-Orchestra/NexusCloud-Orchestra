"""Free-tier guard: which account a connection is, monthly operation counts, per-account locks."""

import sqlalchemy as sa
from alembic import op

revision = "0009_free_tier_guard"
down_revision = "0008_measured_usage"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("cloud_connections") as batch:
        batch.add_column(sa.Column("backend_key", sa.String(64)))
        batch.create_index("ix_cloud_connections_backend_key", ["backend_key"])
    op.create_table(
        "backend_usage",
        sa.Column("backend_key", sa.String(64), primary_key=True),
        sa.Column("period", sa.String(7), primary_key=True),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("write_ops", sa.BigInteger(), nullable=False),
        sa.Column("read_ops", sa.BigInteger(), nullable=False),
    )
    op.create_table(
        "backend_locks",
        sa.Column("backend_key", sa.String(64), primary_key=True),
        sa.Column("version", sa.BigInteger(), nullable=False),
    )


def downgrade():
    op.drop_table("backend_locks")
    op.drop_table("backend_usage")
    with op.batch_alter_table("cloud_connections") as batch:
        batch.drop_index("ix_cloud_connections_backend_key")
        batch.drop_column("backend_key")
