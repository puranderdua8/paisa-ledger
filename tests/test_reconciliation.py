"""Milestone 4: reconciliation finds what is wrong, and only that.

The shared test database cannot be emptied and other tests leave drift in it on purpose,
so the runs here use a database of their own, seeded once for the module.
"""

import asyncio

import psycopg
import pytest
from psycopg.rows import dict_row

from app.ledger import transfer_service
from app.recon import runner
from scripts import corrupt, scratch_db, seed

pytestmark = pytest.mark.req("R10")

DB = "paisa_recon_test"


@pytest.fixture(scope="module")
def books():
    """A freshly migrated database holding 10,000 transfers. Clean until corrupted."""
    scratch_db.create(DB)
    return seed.seed(scratch_db.owner_url(DB), users=200, transfers=10_000)


async def reconcile() -> dict:
    run_id = await runner.reconcile("test", database_url=scratch_db.app_url(DB))
    async with await psycopg.AsyncConnection.connect(
        scratch_db.app_url(DB), row_factory=dict_row
    ) as conn:
        return await runner.load_run(conn, run_id)


def roots(run: dict) -> list[dict]:
    return [m for m in run["mismatches"] if m["explained_by_mismatch_id"] is None]


@pytest.mark.req("M4.checks")
async def test_clean_books_report_nothing(books):
    run = await reconcile()
    assert (run["status"], run["finding_count"], run["problem_count"]) == ("ok", 0, 0)
    assert run["mismatches"] == []
    assert run["finished_at"] >= run["started_at"]


@pytest.mark.req("M4.repeatable-read")
async def test_payments_committing_during_a_run_are_not_mismatches(books):
    source, destination = books.wallet_ids[0], books.wallet_ids[1]
    with psycopg.connect(scratch_db.owner_url(DB)) as conn:
        user_id = conn.execute("SELECT user_id FROM accounts WHERE id = %s", (source,)).fetchone()[
            0
        ]
    done = asyncio.Event()

    async def keep_paying() -> int:
        count = 0
        async with await psycopg.AsyncConnection.connect(
            scratch_db.app_url(DB), row_factory=dict_row, autocommit=True
        ) as conn:
            await transfer_service.top_up(conn, user_id=user_id, wallet_id=source, amount=10**6)
            while not done.is_set():
                await transfer_service.pay(
                    conn,
                    user_id=user_id,
                    from_wallet_id=source,
                    to_wallet_id=destination,
                    amount=1,
                )
                count += 1
        return count

    payments = asyncio.create_task(keep_paying())
    try:
        runs = [await reconcile() for _ in range(5)]
    finally:
        done.set()
    assert await payments > 0
    assert [r["finding_count"] for r in runs] == [0] * 5


@pytest.mark.req("M4.single-run")
async def test_a_second_run_is_refused_while_one_holds_the_lock(books):
    async with await psycopg.AsyncConnection.connect(scratch_db.app_url(DB)) as holder:
        await holder.execute("SELECT 1 FROM job_locks WHERE job_name = 'reconciliation' FOR UPDATE")
        with pytest.raises(runner.AlreadyRunning):
            await asyncio.wait_for(reconcile(), timeout=5)
        await holder.rollback()
    assert (await reconcile())["status"] == "ok"


async def test_a_failing_check_is_recorded_as_errored(books, monkeypatch):
    monkeypatch.setattr(runner, "CHECKS", [("orphans", "SELECT 1 / 0")])
    with pytest.raises(psycopg.errors.DivisionByZero):
        await reconcile()
    with psycopg.connect(scratch_db.owner_url(DB)) as conn:
        status, error = conn.execute(
            "SELECT status, error FROM recon_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert status == "errored"
    assert "DivisionByZero" in error


# Keep last: the damage cannot be undone.
@pytest.mark.req("M4.acceptance", "M4.report-only", "M4.checks")
async def test_three_corruptions_are_reported_as_exactly_those_three(books):
    damage = corrupt.corrupt(scratch_db.owner_url(DB))

    def snapshot() -> tuple:
        with psycopg.connect(scratch_db.owner_url(DB)) as conn:
            return conn.execute(
                "SELECT (SELECT count(*) FROM ledger_entries), "
                "       (SELECT sum(amount) FROM ledger_entries), "
                "       (SELECT sum(abs(balance)) FROM accounts), "
                "       (SELECT count(*) FROM transfers)"
            ).fetchone()

    before = snapshot()
    run = await reconcile()

    assert run["status"] == "mismatch"
    assert run["problem_count"] == 3
    assert sorted((m["check_name"], m["entity_id"]) for m in roots(run)) == sorted(
        [
            ("transfer_balance", damage["altered"]["transfer_id"]),
            ("transfer_balance", damage["deleted"]["transfer_id"]),
            ("stored_balance", damage["tampered"]["account_id"]),
        ]
    )

    # Everything else reported is a symptom of those, on the accounts they touched.
    with psycopg.connect(scratch_db.owner_url(DB)) as conn:
        touched = {
            account
            for row in conn.execute(
                "SELECT from_account_id, to_account_id FROM transfers WHERE id = ANY(%s)",
                ([damage["altered"]["transfer_id"], damage["deleted"]["transfer_id"]],),
            )
            for account in row
        }
    symptoms = [m for m in run["mismatches"] if m["explained_by_mismatch_id"] is not None]
    assert {m["check_name"] for m in symptoms} == {"global_balance", "stored_balance"}
    assert {m["entity_id"] for m in symptoms if m["entity_type"] == "account"} <= touched
    assert run["finding_count"] == 3 + len(symptoms)

    assert snapshot() == before, "reconciliation must not repair anything"
    assert (await reconcile())["problem_count"] == 3
