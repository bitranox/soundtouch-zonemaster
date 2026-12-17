"""The PostgreSQL arm's throwaway database is shared by every checkout and every worker that names it.

Each PostgreSQL case empties that database before and after itself, so two of them running at once -
in two checkouts, or on two workers of one run - drop each other's tables mid-test. The fixture that
hands a case the database therefore holds a session advisory lock on the server for the whole case,
and every other case waits for it. Pinned here: while a case holds the database, no other session
can take that lock, and the lock is not the one the house's own writer takes, so a store under test
never waits on its own test fixture.
"""

import pytest
from conftest import POSTGRES_URL, TEST_DATABASE_LOCK, postgres_engine
from sqlalchemy import text

from soundtouch_zonemaster.adapters.files.house_db import ADVISORY_KEY

pytestmark = pytest.mark.skipif(POSTGRES_URL is None, reason="no PostgreSQL arm configured")


@pytest.mark.parametrize("house_database", ["postgresql"], indirect=True)
def test_while_a_case_holds_the_test_database_no_other_session_can_take_it(house_database: str) -> None:
    engine = postgres_engine(house_database)
    try:
        with engine.connect() as other:
            taken = other.execute(
                text("SELECT pg_try_advisory_lock(:first, :second)"),
                {"first": TEST_DATABASE_LOCK[0], "second": TEST_DATABASE_LOCK[1]},
            ).scalar_one()
            if taken:
                other.execute(
                    text("SELECT pg_advisory_unlock(:first, :second)"),
                    {"first": TEST_DATABASE_LOCK[0], "second": TEST_DATABASE_LOCK[1]},
                )
            writer = other.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": ADVISORY_KEY}).scalar_one()
            if writer:
                other.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": ADVISORY_KEY})
            other.rollback()
    finally:
        engine.dispose()

    assert taken is False, "another session took the test database while this case held it"
    assert writer is True, "the house's own writer lock must stay free of the test fixture's lock"
