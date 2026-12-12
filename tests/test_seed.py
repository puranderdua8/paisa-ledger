"""The seed script loads the volumes the brief asks for, through the same triggers."""

import psycopg
import pytest

from app.recon.runner import run_checks
from scripts import scratch_db, seed

pytestmark = pytest.mark.req("S6")

DB = "paisa_seed_test"


async def test_default_seed_loads_full_volume_with_clean_books():
    scratch_db.create(DB)
    seed.seed(scratch_db.owner_url(DB))

    async with await psycopg.AsyncConnection.connect(scratch_db.owner_url(DB)) as conn:
        cur = await conn.execute(
            "SELECT (SELECT count(*) FROM users), "
            "       (SELECT count(*) FROM accounts WHERE kind = 'user_wallet'), "
            "       (SELECT count(*) FROM transfers), "
            "       (SELECT count(*) FROM ledger_entries)"
        )
        assert await cur.fetchone() == (1_000, 2_000, 100_000, 200_000)
        assert await run_checks(conn) == []
