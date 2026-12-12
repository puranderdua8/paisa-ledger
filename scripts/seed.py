"""Load realistic data: users, two wallets each, and a history of transfers.

    uv run python scripts/seed.py                    # 1,000 users, 2,000 wallets, 100,000 transfers

The flows are generated here, in order, never overdrawing a wallet, then loaded with COPY
in one transaction. Nothing is switched off: the triggers audit every transfer and check
that every one balances at COMMIT, so a bug in this script cannot leave bad books.
"""

from __future__ import annotations

import argparse
import os
import random
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import psycopg

USERS = 1_000
WALLETS = 2_000
WALLETS_PER_USER = WALLETS // USERS
TRANSFERS = 100_000
DEFAULT_URL = "postgresql://ledger_owner:owner@localhost:5544/paisa"
HISTORY = timedelta(days=90)
FEE = 500


@dataclass
class Seeded:
    users: int
    wallet_ids: list[int]
    transfers: int
    entries: int
    whale_wallet_id: int | None


def _reserve_ids(conn, table: str, count: int) -> list[int]:
    """Take ids from the identity sequence, so rows can be linked before they exist."""
    rows = conn.execute(
        "SELECT nextval(pg_get_serial_sequence(%s, 'id')) FROM generate_series(1, %s)",
        (table, count),
    ).fetchall()
    return [r[0] for r in rows]


def _plan(rng: random.Random, wallets: list[int], system: dict[str, int], count: int, whale: int):
    """`count` transfers as (type, amount, from, to, parent index), in time order.

    Every wallet is topped up first. After that the mix is mostly payments, and nothing
    spends more than the wallet holds at that point. `whale` of the transfers are
    one-rupee payments touching the first wallet, to give it a very long statement.
    """
    balance = dict.fromkeys(wallets, 0)
    out: list[tuple] = []

    def add(type_, amount, source, destination, parent=None):
        out.append((type_, amount, source, destination, parent))
        if source in balance:
            balance[source] -= amount
        if destination in balance:
            balance[destination] += amount

    for wallet in wallets[:count]:
        add("topup", rng.randrange(1_000_00, 50_000_00), system["cash_in"], wallet)

    whale_left = min(whale, count - len(out))
    while len(out) < count:
        remaining = count - len(out)
        if whale_left and rng.random() < whale_left / remaining:
            other = rng.choice(wallets[1:])
            source, destination = (wallets[0], other) if rng.random() < 0.5 else (other, wallets[0])
            if balance[source] >= 100:
                add("p2p", 100, source, destination)
                whale_left -= 1
                continue
        source = rng.choice(wallets)
        roll = rng.random()
        if roll < 0.15 or balance[source] < 1_000_00:
            add("topup", rng.randrange(1_000_00, 20_000_00), system["cash_in"], source)
        elif roll < 0.20 and remaining >= 2:
            amount = rng.randrange(100_00, balance[source] // 2)
            add("withdrawal", amount, source, system["cash_out"])
            add("fee", FEE, source, system["fee_revenue"], parent=len(out) - 1)
        else:
            destination = rng.choice(wallets)
            if destination != source:
                add("p2p", rng.randrange(1_00, balance[source] // 4), source, destination)
    return out


def seed(
    url: str,
    *,
    users: int = USERS,
    wallets_per_user: int = WALLETS_PER_USER,
    transfers: int = TRANSFERS,
    whale: int = 0,
    random_seed: int = 42,
) -> Seeded:
    rng = random.Random(random_seed)
    tag = uuid.uuid4()  # keeps emails and phones unique when the script is run again
    phone_base = tag.int % 10**11

    with psycopg.connect(url) as conn, conn.transaction():
        conn.execute("SELECT set_config('app.actor', 'seed', true)")
        system = dict(
            conn.execute("SELECT system_code, id FROM accounts WHERE kind = 'system'").fetchall()
        )
        user_ids = _reserve_ids(conn, "users", users)
        wallet_ids = _reserve_ids(conn, "accounts", users * wallets_per_user)
        plan = _plan(rng, wallet_ids, system, transfers, whale)
        transfer_ids = _reserve_ids(conn, "transfers", len(plan))
        now = datetime.now(UTC)
        step = HISTORY / max(len(plan), 1)
        times = [now - HISTORY + step * i for i in range(len(plan))]

        with conn.cursor() as cur:
            with cur.copy("COPY users (id, name, email, phone, kyc_status) FROM STDIN") as copy:
                for n, user_id in enumerate(user_ids):
                    copy.write_row(
                        (
                            user_id,
                            f"Seed User {n}",
                            f"seed-{tag.hex[:12]}-{n}@example.com",
                            f"+9{(phone_base + n) % 10**11:011d}",
                            "verified" if rng.random() < 0.8 else "pending",
                        )
                    )
            with cur.copy("COPY accounts (id, user_id, kind, label) FROM STDIN") as copy:
                for n, wallet_id in enumerate(wallet_ids):
                    user_id = user_ids[n // wallets_per_user]
                    copy.write_row(
                        (wallet_id, user_id, "user_wallet", f"wallet {n % wallets_per_user + 1}")
                    )
            with cur.copy(
                "COPY transfers (id, type, status, amount, from_account_id, to_account_id, "
                "initiated_by, parent_transfer_id, created_at, posted_at) FROM STDIN"
            ) as copy:
                for (type_, amount, source, destination, parent), tid, at in zip(
                    plan, transfer_ids, times, strict=True
                ):
                    parent_id = transfer_ids[parent] if parent is not None else None
                    copy.write_row(
                        (
                            tid,
                            type_,
                            "posted",
                            amount,
                            source,
                            destination,
                            "seed",
                            parent_id,
                            at,
                            at,
                        )
                    )
            with cur.copy(
                "COPY ledger_entries (transfer_id, account_id, direction, amount, created_at) "
                "FROM STDIN"
            ) as copy:
                for (_, amount, source, destination, _), tid, at in zip(
                    plan, transfer_ids, times, strict=True
                ):
                    copy.write_row((tid, source, "debit", amount, at))
                    copy.write_row((tid, destination, "credit", amount, at))

        deltas: dict[int, int] = {}
        for _, amount, source, destination, _ in plan:
            deltas[source] = deltas.get(source, 0) - amount
            deltas[destination] = deltas.get(destination, 0) + amount
        # In id order, the same order the money path locks in.
        for account_id in sorted(deltas):
            conn.execute(
                "UPDATE accounts SET balance = balance + %s WHERE id = %s",
                (deltas[account_id], account_id),
            )

    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("ANALYZE users, accounts, transfers, ledger_entries, transfer_status_history")

    return Seeded(
        users=users,
        wallet_ids=wallet_ids,
        transfers=len(plan),
        entries=2 * len(plan),
        whale_wallet_id=wallet_ids[0] if whale else None,
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--users", type=int, default=USERS)
    ap.add_argument("--transfers", type=int, default=TRANSFERS)
    ap.add_argument("--database-url", default=os.environ.get("OWNER_DATABASE_URL", DEFAULT_URL))
    args = ap.parse_args()

    started = time.perf_counter()
    s = seed(args.database_url, users=args.users, transfers=args.transfers)
    print(
        f"seeded {s.users:,} users, {len(s.wallet_ids):,} wallets, {s.transfers:,} transfers "
        f"and {s.entries:,} ledger entries in {time.perf_counter() - started:.1f}s"
    )


if __name__ == "__main__":
    main()
