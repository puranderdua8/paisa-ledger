"""Fire many concurrent payments at one wallet and see what survives.

    uv run python scripts/break_it.py                   # all three modes
    uv run python scripts/break_it.py --mode naive

  naive         no locks, check in code, write an absolute balance (read committed)
  serializable  the same code at serializable, retried until it is not aborted
  locked        the real money path: read committed + SELECT ... FOR UPDATE

The naive mode leaves a wallet whose balance disagrees with the ledger, for good, because
the ledger cannot be edited. So this runs against paisa_test unless told otherwise.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import random
import sys
import time
import uuid
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from psycopg import AsyncConnection, IsolationLevel, errors  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402
from psycopg_pool import AsyncConnectionPool  # noqa: E402

from app.errors import DomainError  # noqa: E402
from app.ledger import transfer_service  # noqa: E402
from app.ledger.naive_transfer import naive_transfer  # noqa: E402

DEFAULT_URL = "postgresql://ledger_app:app@localhost:5544/paisa_test"
MODES = ("naive", "serializable", "locked")


async def new_wallet(conn: AsyncConnection) -> tuple[int, int]:
    tag = uuid.uuid4()
    cur = await conn.execute(
        "INSERT INTO users (name, email, phone) VALUES ('Lab', %s, %s) RETURNING id",
        (f"{tag.hex}@example.com", f"+91{tag.int % 10**12:012d}"),
    )
    user_id = (await cur.fetchone())["id"]
    cur = await conn.execute(
        "INSERT INTO accounts (user_id, kind, label) VALUES (%s, 'user_wallet', 'lab') "
        "RETURNING id",
        (user_id,),
    )
    return user_id, (await cur.fetchone())["id"]


async def run(mode: str, url: str, requests: int, amount: int, funds: int) -> dict:
    level = IsolationLevel.SERIALIZABLE if mode == "serializable" else IsolationLevel.READ_COMMITTED

    async def configure(conn):
        await conn.set_isolation_level(level)

    async with AsyncConnectionPool(
        url,
        min_size=20,
        max_size=20,
        kwargs={"row_factory": dict_row, "autocommit": True},
        configure=configure,
        open=False,
    ) as pool:
        await pool.wait()
        async with pool.connection() as conn:
            # Many payments from one wallet is the point here; the fraud rules would hold them.
            cur = await conn.execute("SELECT code FROM risk_rules WHERE enabled")
            enabled = [row["code"] for row in await cur.fetchall()]
            await conn.execute("UPDATE risk_rules SET enabled = false")
            user_id, source = await new_wallet(conn)
            _, destination = await new_wallet(conn)
            await transfer_service.top_up(conn, user_id=user_id, wallet_id=source, amount=funds)

        outcomes: Counter[str] = Counter()

        async def one() -> None:
            while True:
                try:
                    async with pool.connection(timeout=120) as conn:
                        if mode == "locked":
                            await transfer_service.pay(
                                conn,
                                user_id=user_id,
                                from_wallet_id=source,
                                to_wallet_id=destination,
                                amount=amount,
                            )
                        else:
                            await naive_transfer(
                                conn,
                                from_wallet_id=source,
                                to_wallet_id=destination,
                                amount=amount,
                            )
                    outcomes["succeeded"] += 1
                    return
                except DomainError:
                    outcomes["rejected"] += 1
                    return
                except errors.SerializationFailure:
                    outcomes["retries"] += 1
                    await asyncio.sleep(random.uniform(0, 0.02))

        started = time.perf_counter()
        await asyncio.gather(*(one() for _ in range(requests)))
        seconds = time.perf_counter() - started

        async with pool.connection() as conn:
            cur = await conn.execute(
                "SELECT a.balance AS stored, "
                "  (SELECT coalesce(sum(CASE direction WHEN 'credit' THEN amount "
                "                       ELSE -amount END), 0)::bigint "
                "     FROM ledger_entries WHERE account_id = a.id) AS ledger "
                "  FROM accounts a WHERE a.id = %s",
                (source,),
            )
            balances = await cur.fetchone()
            await conn.execute(
                "UPDATE risk_rules SET enabled = true WHERE code = ANY(%s)", (enabled,)
            )

    return {"mode": mode, "seconds": seconds, **outcomes, **balances}


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--mode", choices=MODES, action="append", help="default: all three")
    ap.add_argument("--requests", type=int, default=100)
    ap.add_argument("--amount", type=int, default=1_000, help="paise per payment")
    ap.add_argument("--funds", type=int, default=50_000, help="starting balance in paise")
    ap.add_argument("--db-url", default=os.environ.get("DATABASE_URL", DEFAULT_URL))
    args = ap.parse_args()

    print(f"{args.requests} concurrent payments of {args.amount} from a wallet of {args.funds}\n")
    print("| mode | succeeded | rejected | retries | stored balance | ledger balance | seconds |")
    print("|---|---|---|---|---|---|---|")
    for mode in args.mode or MODES:
        r = await run(mode, args.db_url, args.requests, args.amount, args.funds)
        print(
            f"| {mode} | {r.get('succeeded', 0)} | {r.get('rejected', 0)} | {r.get('retries', 0)} "
            f"| {r['stored']} | {r['ledger']} | {r['seconds']:.2f} |"
        )


if __name__ == "__main__":
    asyncio.run(main())
