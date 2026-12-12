"""Damage the books on purpose, the way a bad manual fix in production would.

    uv run python scripts/corrupt.py --yes

Three separate problems, on three sets of accounts that do not overlap:

  1. one ledger entry's amount is altered
  2. one credit entry is deleted
  3. one wallet's stored balance is changed

It connects as the schema owner and switches the append-only trigger off for its own
transaction. There is no undo: reconciliation reports the damage, it does not repair it.
"""

from __future__ import annotations

import argparse
import os
import sys

import psycopg

DEFAULT_URL = "postgresql://ledger_owner:owner@localhost:5544/paisa"


def corrupt(url: str) -> dict:
    with psycopg.connect(url) as conn, conn.transaction():
        used: set[int] = set()

        def pick_payment() -> tuple[int, int, int]:
            row = conn.execute(
                "SELECT id, from_account_id, to_account_id FROM transfers "
                " WHERE type = 'p2p' AND status = 'posted' "
                "   AND from_account_id <> ALL(%(used)s) AND to_account_id <> ALL(%(used)s) "
                " ORDER BY random() LIMIT 1",
                {"used": list(used)},
            ).fetchone()
            if row is None:
                sys.exit("not enough posted payments to corrupt; run scripts/seed.py first")
            used.update(row[1:])
            return row

        altered_transfer = pick_payment()[0]
        deleted_transfer = pick_payment()[0]
        wallet = conn.execute(
            "SELECT id FROM accounts WHERE kind = 'user_wallet' AND id <> ALL(%s) "
            " ORDER BY random() LIMIT 1",
            (list(used),),
        ).fetchone()[0]

        # ALTER TABLE is transactional: the trigger is back on when this commits.
        conn.execute("ALTER TABLE ledger_entries DISABLE TRIGGER ledger_entries_append_only")
        altered_entry = conn.execute(
            "UPDATE ledger_entries SET amount = amount + 100 "
            " WHERE transfer_id = %s AND direction = 'debit' RETURNING id",
            (altered_transfer,),
        ).fetchone()[0]
        deleted_entry = conn.execute(
            "DELETE FROM ledger_entries "
            " WHERE transfer_id = %s AND direction = 'credit' RETURNING id",
            (deleted_transfer,),
        ).fetchone()[0]
        conn.execute("ALTER TABLE ledger_entries ENABLE TRIGGER ledger_entries_append_only")
        conn.execute("UPDATE accounts SET balance = balance + 12345 WHERE id = %s", (wallet,))

    return {
        "altered": {"transfer_id": altered_transfer, "entry_id": altered_entry},
        "deleted": {"transfer_id": deleted_transfer, "entry_id": deleted_entry},
        "tampered": {"account_id": wallet},
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--yes", action="store_true", help="required: this damages the database")
    ap.add_argument("--database-url", default=os.environ.get("OWNER_DATABASE_URL", DEFAULT_URL))
    args = ap.parse_args()
    if not args.yes:
        sys.exit("this permanently damages the books; pass --yes to go ahead")
    for name, what in corrupt(args.database_url).items():
        print(f"{name}: {what}")


if __name__ == "__main__":
    main()
