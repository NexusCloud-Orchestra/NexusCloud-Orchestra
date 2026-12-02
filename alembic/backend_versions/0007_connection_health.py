"""Connection health: failure count, backoff end and a short error code."""

import sqlalchemy as sa
from alembic import op

revision = "0007_connection_health"
down_revision = "0006_api_keys"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("cloud_connections") as batch:
        batch.add_column(sa.Column("failure_count", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("unhealthy_until", sa.DateTime(timezone=True)))
        batch.add_column(sa.Column("last_error_code", sa.String(40)))


def downgrade():
    with op.batch_alter_table("cloud_connections") as batch:
        batch.drop_column("last_error_code")
        batch.drop_column("unhealthy_until")
        batch.drop_column("failure_count")
