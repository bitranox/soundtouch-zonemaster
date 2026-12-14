"""The web page's favourite stations.

A frozen description of the change, never an import of ``house_schema`` (see 0001's docstring).
A downgrade drops the table and every favourite with it; nothing else refers to it.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision: str | None = "0004"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "favourite",
        sa.Column("position", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("station", sa.Text, nullable=False),
        sa.Column("shelf_kind", sa.Text, nullable=False),
        sa.Column("shelf_key", sa.Text, nullable=False),
        sa.Column("added_at", sa.Text, nullable=False),
        sa.UniqueConstraint("station", "shelf_kind", "shelf_key", name="favourite_once"),
        sa.CheckConstraint("shelf_kind IN ('2', '3')", name="favourite_shelf_kind"),
        sqlite_strict=True,
    )


def downgrade() -> None:
    op.drop_table("favourite")
