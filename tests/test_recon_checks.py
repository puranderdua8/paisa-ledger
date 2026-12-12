"""Damage the acceptance run does not cause. Each case is built in a transaction that is
rolled back, so the checks see it and nothing else ever does."""

import os

import psycopg
import pytest

from app.recon.runner import Finding, link_symptoms, run_checks
from tests.helpers import make_wallet, pay

pytestmark = pytest.mark.req("M4.checks")


async def findings_after(damage_sql: list[tuple[str, tuple]]) -> list[Finding]:
    async with await psycopg.AsyncConnection.connect(os.environ["OWNER_DATABASE_URL"]) as conn:
        try:
            for sql, params in damage_sql:
                await conn.execute(sql, params)
            return await run_checks(conn)
        finally:
            await conn.rollback()


def about(findings: list[Finding], entity_type: str, entity_id: int) -> dict[str, Finding]:
    return {
        f.check_name: f
        for f in findings
        if f.entity_type == entity_type and f.entity_id == entity_id
    }


@pytest.fixture
async def paid(client):
    a, b = await make_wallet(client, funds=1_000), await make_wallet(client)
    r = await pay(client, a, b, 400)
    assert r.status_code == 201, r.text
    return a, b, r.json()["id"]


APPEND_ONLY_OFF = ("ALTER TABLE ledger_entries DISABLE TRIGGER ledger_entries_append_only", ())


async def test_a_transfer_with_no_entries_is_an_orphan(paid):
    a, b, tid = paid
    findings = await findings_after(
        [APPEND_ONLY_OFF, ("DELETE FROM ledger_entries WHERE transfer_id = %s", (tid,))]
    )
    orphan = about(findings, "transfer", tid)["orphans"]
    assert (orphan.expected, orphan.actual) == (400, 0)
    assert "transfer_balance" not in about(findings, "transfer", tid)
    # both wallets now look drifted, and both are put down to the orphan
    assert about(findings, "account", a.id)["stored_balance"].explained_by is orphan
    assert about(findings, "account", b.id)["stored_balance"].explained_by is orphan


async def test_an_entry_with_no_transfer_is_an_orphan(paid):
    a, _, _ = paid
    findings = await findings_after(
        [
            ("ALTER TABLE ledger_entries DROP CONSTRAINT ledger_entries_transfer_id_fkey", ()),
            ("ALTER TABLE ledger_entries DISABLE TRIGGER ledger_entries_balanced", ()),
            (
                "INSERT INTO ledger_entries (transfer_id, account_id, direction, amount) "
                "VALUES (-1, %s, 'credit', 70)",
                (a.id,),
            ),
        ]
    )
    [orphan] = [f for f in findings if f.check_name == "orphans" and f.details["transfer_id"] == -1]
    assert (orphan.entity_type, orphan.actual) == ("ledger_entry", 70)
    assert about(findings, "account", a.id)["stored_balance"].explained_by is orphan


async def test_a_wallet_overdrawn_by_its_entries_is_reported(paid):
    a, _, tid = paid
    findings = await findings_after(
        [
            APPEND_ONLY_OFF,
            (
                "UPDATE ledger_entries SET amount = 5000 "
                " WHERE transfer_id = %s AND direction = 'debit'",
                (tid,),
            ),
        ]
    )
    broken = about(findings, "transfer", tid)["transfer_balance"]
    assert (broken.expected, broken.actual) == (400, 5_000)
    wallet = about(findings, "account", a.id)
    assert wallet["overdraft"].actual == -4_000
    assert wallet["overdraft"].explained_by is broken
    assert wallet["stored_balance"].explained_by is broken


async def test_a_balance_edited_on_top_of_a_broken_transfer_stays_its_own_problem(paid):
    a, _, tid = paid
    findings = await findings_after(
        [
            APPEND_ONLY_OFF,
            (
                "UPDATE ledger_entries SET amount = amount + 1 "
                " WHERE transfer_id = %s AND direction = 'debit'",
                (tid,),
            ),
            ("UPDATE accounts SET balance = balance + 9 WHERE id = %s", (a.id,)),
        ]
    )
    assert about(findings, "account", a.id)["stored_balance"].explained_by is None


def test_symptoms_are_not_linked_to_causes_that_do_not_add_up():
    cause = Finding("transfer_balance", "transfer", 1, 100, 110, {"account_deltas": {"7": 10}})
    drift = Finding("stored_balance", "account", 7, 500, 600, {})
    link_symptoms([cause, drift])
    assert drift.explained_by is None
