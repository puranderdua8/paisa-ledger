"""Read-only views of the books, used to assert what really happened."""

import os

import psycopg


def query(sql: str, *params) -> list[tuple]:
    with psycopg.connect(os.environ["OWNER_DATABASE_URL"], autocommit=True) as conn:
        return conn.execute(sql, params).fetchall()


def derived_balance(account_id: int) -> int:
    return query(
        "SELECT coalesce(sum(CASE direction WHEN 'credit' THEN amount ELSE -amount END), 0)"
        "::bigint FROM ledger_entries WHERE account_id = %s",
        account_id,
    )[0][0]


def stored_balance(account_id: int) -> int:
    return query("SELECT balance FROM accounts WHERE id = %s", account_id)[0][0]


def global_imbalance() -> int:
    return query(
        "SELECT coalesce(sum(CASE direction WHEN 'debit' THEN amount ELSE -amount END), 0)::bigint "
        "FROM ledger_entries"
    )[0][0]


def transfers_from(account_id: int) -> int:
    return query("SELECT count(*) FROM transfers WHERE from_account_id = %s", account_id)[0][0]
