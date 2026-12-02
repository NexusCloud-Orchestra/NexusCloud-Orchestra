"""What the provider was last measured to hold for each connection."""

import sqlalchemy as sa
from alembic import op

revision = "0008_measured_usage"
down_revision = "0007_connection_health"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("cloud_connections") as batch:
        batch.add_column(sa.Column("measured_used_bytes", sa.BigInteger()))
        batch.add_column(sa.Column("measured_recorded_bytes", sa.BigInteger()))
        batch.add_column(sa.Column("measured_at", sa.DateTime(timezone=True)))


def downgrade():
    with op.batch_alter_table("cloud_connections") as batch:
        batch.drop_column("measured_at")
        batch.drop_column("measured_recorded_bytes")
        batch.drop_column("measured_used_bytes")
