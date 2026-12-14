"""The station library's tables.

A frozen description of the change, never an import of ``house_schema`` (see 0001's docstring).
Before any table is made, the channel list is read: a house channel on a number the library now
takes (four or more digits starting with 2 or 3) could never be dialled again, so the upgrade is
refused naming every such number, and the database stays at 0003. The rule is written out here
rather than imported for the same reason the tables are: a migration describes the schema it
was written for, whatever the domain says later.

A downgrade drops the six tables, and with them every permanent number this house gave.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.sqlite import REAL

from soundtouch_zonemaster.application.errors import StoreError

revision = "0004"
down_revision: str | None = "0003"
branch_labels: str | None = None
depends_on: str | None = None

_REAL = sa.Float().with_variant(REAL(), "sqlite")
_KEYS = "123456"
_LIBRARY_PREFIXES = "23"
_LIBRARY_MIN_DIGITS = 4


def _taken_by_the_library(number: str) -> bool:
    """The library's numbers as 0004 knew them: four or more digits the keys can press, starting with 2 or 3."""
    return (
        len(number) >= _LIBRARY_MIN_DIGITS
        and number[0] in _LIBRARY_PREFIXES
        and all(digit in _KEYS for digit in number)
    )


def _refuse_a_shadowed_house_channel() -> None:
    numbers = op.get_bind().execute(sa.text("SELECT number FROM channel ORDER BY position")).scalars().all()
    shadowed = [str(number) for number in numbers if _taken_by_the_library(str(number))]
    if shadowed:
        message = (
            "the house channel list holds numbers the station library takes "
            f"({', '.join(shadowed)}); renumber them with the previous version "
            "(channels export, edit, channels import) before upgrading"
        )
        raise StoreError(message)


def upgrade() -> None:
    _refuse_a_shadowed_house_channel()
    op.create_table(
        "station",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("url", sa.Text, nullable=False),
        sa.Column("codec", sa.Text, nullable=False),
        sa.Column("bitrate", sa.Integer, nullable=False),
        sa.Column("country", sa.Text, nullable=False),
        sa.Column("votes", sa.Integer, nullable=False),
        sa.Column("homepage", sa.Text, nullable=False),
        sa.Column("favicon", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("retired_at", sa.Text),
        sa.CheckConstraint("status IN ('active', 'retired')", name="station_status"),
        sqlite_strict=True,
    )
    op.create_index("station_country", "station", ["country"])
    op.create_table(
        "station_style",
        sa.Column("slot", sa.Text, primary_key=True),
        sa.Column("station", sa.Text, primary_key=True),
        sqlite_strict=True,
    )
    op.create_table(
        "style",
        sa.Column("slot", sa.Text, primary_key=True),
        sa.Column("name", sa.Text, nullable=False),
        sqlite_strict=True,
    )
    op.create_table(
        "country_number",
        sa.Column("country", sa.Text, primary_key=True),
        sa.Column("number", sa.Text, nullable=False),
        sa.UniqueConstraint("number", name="country_number_unique"),
        sqlite_strict=True,
    )
    op.create_table(
        "library_number",
        sa.Column("shelf_kind", sa.Text, nullable=False),
        sa.Column("shelf_key", sa.Text, nullable=False),
        sa.Column("rank_index", sa.Integer, nullable=False, autoincrement=False),
        sa.Column("station", sa.Text, nullable=False),
        sa.Column("given_at", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("shelf_kind", "shelf_key", "rank_index", name="library_number_pk"),
        sa.UniqueConstraint("shelf_kind", "shelf_key", "station", name="library_number_one_per_shelf"),
        sa.CheckConstraint("rank_index >= 7", name="library_number_permanent_rank"),
        sa.CheckConstraint("shelf_kind IN ('2', '3')", name="library_number_shelf_kind"),
        sqlite_strict=True,
    )
    op.create_table(
        "library_meta",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("sha", sa.Text, nullable=False),
        sa.Column("loaded_at", sa.Text, nullable=False),
        sa.Column("stations", sa.Integer, nullable=False),
        sa.Column("bad_lines", sa.Integer, nullable=False),
        sa.Column("seconds", _REAL, nullable=False),
        sa.CheckConstraint("id = 1", name="library_meta_one_row"),
        sqlite_strict=True,
    )


def downgrade() -> None:
    for table in ("library_meta", "library_number", "country_number", "style", "station_style", "station"):
        op.drop_table(table)
