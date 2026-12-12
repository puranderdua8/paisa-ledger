"""Milestone 1: the database itself refuses states that would break the books.

Every test uses its own connection and rolls back, so nothing is left behind. Where a
rule is only checked at COMMIT, SET CONSTRAINTS ALL IMMEDIATE runs the same check.
"""

import os
import uuid
from contextlib import contextmanager

import psycopg
import pytest
from psycopg import errors

APP_URL = os.environ["DATABASE_URL"]
OWNER_URL = os.environ["OWNER_DATABASE_URL"]


@contextmanager
def rolled_back(url: str):
    conn = psycopg.connect(url)
    try:
        conn.execute("SELECT set_config('app.actor', 'test', true)")
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def db():
    with rolled_back(APP_URL) as conn:
        yield conn


@pytest.fixture
def owner():
    with rolled_back(OWNER_URL) as conn:
        yield conn


def scalar(conn, query, *params):
    return conn.execute(query, params).fetchone()[0]


def new_user(conn) -> int:
    tag = uuid.uuid4()
    return scalar(
        conn,
        "INSERT INTO users (name, email, phone) VALUES (%s, %s, %s) RETURNING id",
        "Asha",
        f"{tag.hex}@example.com",
        f"+91{tag.int % 10**10:010d}",
    )


def new_wallet(conn, user_id=None, label="main", balance=0) -> int:
    return scalar(
        conn,
        "INSERT INTO accounts (user_id, kind, label, balance) "
        "VALUES (%s, 'user_wallet', %s, %s) RETURNING id",
        user_id or new_user(conn),
        label,
        balance,
    )


def system_account(conn, code: str) -> int:
    return scalar(conn, "SELECT id FROM accounts WHERE system_code = %s", code)


def new_transfer(conn, src, dst, amount=1000, status="posted") -> int:
    return scalar(
        conn,
        "INSERT INTO transfers (type, status, amount, from_account_id, to_account_id, "
        "                       initiated_by, posted_at) "
        "VALUES ('p2p', %s, %s, %s, %s, 'test', CASE WHEN %s THEN now() END) RETURNING id",
        status,
        amount,
        src,
        dst,
        status == "posted",
    )


def entry(conn, transfer_id, account_id, direction, amount=1000) -> None:
    conn.execute(
        "INSERT INTO ledger_entries (transfer_id, account_id, direction, amount) "
        "VALUES (%s, %s, %s, %s)",
        (transfer_id, account_id, direction, amount),
    )


def check_now(conn) -> None:
    conn.execute("SET CONSTRAINTS ALL IMMEDIATE")


def posted_transfer(conn) -> tuple[int, int, int]:
    src, dst = new_wallet(conn), new_wallet(conn)
    tid = new_transfer(conn, src, dst)
    entry(conn, tid, src, "debit")
    entry(conn, tid, dst, "credit")
    return tid, src, dst


# --- wallets ------------------------------------------------------------------


@pytest.mark.req("R2")
def test_user_can_hold_several_wallets_with_distinct_labels(db):
    user = new_user(db)
    new_wallet(db, user, "main")
    new_wallet(db, user, "savings")
    assert scalar(db, "SELECT count(*) FROM accounts WHERE user_id = %s", user) == 2
    with pytest.raises(errors.UniqueViolation):
        new_wallet(db, user, "main")


@pytest.mark.req("R2")
def test_wallet_currency_must_be_inr(db):
    user = new_user(db)
    with pytest.raises(errors.CheckViolation):
        db.execute(
            "INSERT INTO accounts (user_id, kind, label, currency) "
            "VALUES (%s, 'user_wallet', 'usd', 'USD')",
            (user,),
        )


@pytest.mark.req("R2")
def test_wallet_needs_an_owner(db):
    with pytest.raises(errors.CheckViolation):
        db.execute("INSERT INTO accounts (kind, label) VALUES ('user_wallet', 'orphan')")


# --- balances and amounts -----------------------------------------------------


@pytest.mark.req("R7")
def test_wallet_balance_cannot_go_negative(db):
    wallet = new_wallet(db, balance=500)
    with pytest.raises(errors.CheckViolation):
        db.execute("UPDATE accounts SET balance = balance - 501 WHERE id = %s", (wallet,))


@pytest.mark.req("R7")
def test_system_account_may_go_negative(db):
    cash_in = system_account(db, "cash_in")
    db.execute("UPDATE accounts SET balance = -1000000 WHERE id = %s", (cash_in,))
    assert scalar(db, "SELECT balance FROM accounts WHERE id = %s", cash_in) == -1000000


@pytest.mark.req("M1.positive-amounts")
@pytest.mark.parametrize("amount", [0, -1])
def test_transfer_amount_must_be_positive(db, amount):
    src, dst = new_wallet(db), new_wallet(db)
    with pytest.raises(errors.CheckViolation):
        new_transfer(db, src, dst, amount=amount)


@pytest.mark.req("M1.positive-amounts")
@pytest.mark.parametrize("amount", [0, -1])
def test_entry_amount_must_be_positive(db, amount):
    src, dst = new_wallet(db), new_wallet(db)
    tid = new_transfer(db, src, dst)
    with pytest.raises(errors.CheckViolation):
        entry(db, tid, src, "debit", amount)


# --- double entry -------------------------------------------------------------


@pytest.mark.req("R5")
def test_balanced_transfer_is_accepted(db):
    posted_transfer(db)
    check_now(db)


@pytest.mark.req("R5")
def test_unbalanced_transfer_fails_at_commit():
    conn = psycopg.connect(APP_URL)
    try:
        conn.execute("SELECT set_config('app.actor', 'test', true)")
        src, dst = new_wallet(conn), new_wallet(conn)
        tid = new_transfer(conn, src, dst)
        entry(conn, tid, src, "debit", 1000)
        entry(conn, tid, dst, "credit", 999)
        with pytest.raises(errors.CheckViolation, match="unbalanced"):
            conn.commit()
        conn.rollback()
        assert scalar(conn, "SELECT count(*) FROM transfers WHERE id = %s", tid) == 0
    finally:
        conn.close()


@pytest.mark.req("R5")
@pytest.mark.parametrize(
    "legs",
    [
        [],
        [("src", "debit")],
        [("src", "debit"), ("src", "debit")],
        [("dst", "debit"), ("src", "credit")],
        [("src", "debit"), ("other", "credit")],
    ],
    ids=["no-entries", "one-leg", "two-debits", "swapped-accounts", "wrong-account"],
)
def test_posted_transfer_needs_both_matching_legs(db, legs):
    accounts = {name: new_wallet(db) for name in ("src", "dst", "other")}
    tid = new_transfer(db, accounts["src"], accounts["dst"])
    with pytest.raises(errors.CheckViolation, match="unbalanced"):
        for name, direction in legs:
            entry(db, tid, accounts[name], direction)
        check_now(db)


@pytest.mark.req("R5")
def test_entries_cannot_be_added_to_a_balanced_transfer(db):
    tid, src, dst = posted_transfer(db)
    check_now(db)
    db.execute("SET CONSTRAINTS ALL DEFERRED")
    entry(db, tid, src, "debit")
    entry(db, tid, dst, "credit")
    with pytest.raises(errors.CheckViolation, match="unbalanced"):
        check_now(db)


@pytest.mark.req("R5")
def test_held_transfer_has_no_entries(db):
    src, dst = new_wallet(db), new_wallet(db)
    tid = new_transfer(db, src, dst, status="held")
    check_now(db)
    with pytest.raises(errors.CheckViolation, match="no ledger entries"):
        entry(db, tid, src, "debit")


# --- append-only --------------------------------------------------------------

LEDGER_CHANGES = [
    "UPDATE ledger_entries SET amount = 1",
    "DELETE FROM ledger_entries",
    "TRUNCATE ledger_entries",
]


@pytest.mark.req("R6a")
@pytest.mark.parametrize("statement", LEDGER_CHANGES)
def test_app_role_has_no_privilege_to_change_the_ledger(db, statement):
    with pytest.raises(errors.InsufficientPrivilege):
        db.execute(statement)


@pytest.mark.req("R6a")
@pytest.mark.parametrize("statement", LEDGER_CHANGES)
def test_even_the_owner_cannot_change_the_ledger(owner, statement):
    posted_transfer(owner)
    check_now(owner)
    with pytest.raises(errors.RestrictViolation, match="append-only"):
        owner.execute(statement)


@pytest.mark.req("R6a")
def test_what_a_transfer_moved_cannot_be_rewritten(owner):
    tid, _, _ = posted_transfer(owner)
    with pytest.raises(errors.RestrictViolation):
        owner.execute("UPDATE transfers SET amount = 1 WHERE id = %s", (tid,))


# --- audit trail --------------------------------------------------------------


def history(conn, transfer_id):
    return conn.execute(
        "SELECT from_status::text, to_status::text, changed_by, reason, changed_at IS NOT NULL "
        "FROM transfer_status_history WHERE transfer_id = %s ORDER BY id",
        (transfer_id,),
    ).fetchall()


@pytest.mark.req("R13")
def test_every_status_change_records_who_and_when(db):
    src, dst = new_wallet(db), new_wallet(db)
    tid = new_transfer(db, src, dst, status="held")
    db.execute(
        "SELECT set_config('app.actor', 'admin', true), "
        "set_config('app.reason', 'looks like fraud', true)"
    )
    db.execute("UPDATE transfers SET status = 'rejected' WHERE id = %s", (tid,))
    assert history(db, tid) == [
        (None, "held", "test", None, True),
        ("held", "rejected", "admin", "looks like fraud", True),
    ]


@pytest.mark.req("R13")
def test_status_change_without_an_actor_is_refused(db):
    src, dst = new_wallet(db), new_wallet(db)
    tid = new_transfer(db, src, dst, status="held")
    db.execute("SELECT set_config('app.actor', '', true)")
    with pytest.raises(errors.CheckViolation, match="app.actor"):
        db.execute("UPDATE transfers SET status = 'rejected' WHERE id = %s", (tid,))


@pytest.mark.req("R13")
def test_illegal_status_change_is_refused(db):
    tid, _, _ = posted_transfer(db)
    with pytest.raises(errors.CheckViolation, match="illegal status change"):
        db.execute("UPDATE transfers SET status = 'held', posted_at = NULL WHERE id = %s", (tid,))


@pytest.mark.req("R13")
@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO transfer_status_history (transfer_id, to_status, changed_by) "
        "VALUES (1, 'posted', 'forger')",
        "UPDATE transfer_status_history SET changed_by = 'forger'",
        "DELETE FROM transfer_status_history",
    ],
)
def test_app_role_cannot_forge_the_audit_trail(db, statement):
    with pytest.raises(errors.InsufficientPrivilege):
        db.execute(statement)
