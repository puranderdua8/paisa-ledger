"""How much time does each fraud rule add to a transfer?

    uv run python scripts/bench_rules.py            # against the seeded dev database

Each rule's query is run many times, the way the transfer runs it, in a transaction that is
rolled back. It is timed for an ordinary wallet and for the wallet with the longest history.
`make perf` runs the same measurement on a million ledger entries for docs/performance.md.
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from psycopg import AsyncConnection  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

from app.risk import rules  # noqa: E402

DEFAULT_URL = "postgresql://ledger_owner:owner@localhost:5544/paisa"
RUNS = 500
INDEX_USED = {
    "LARGE_AMOUNT": "none: no query",
    "VELOCITY": "`transfers(from_account_id, created_at)`",
    "NEW_PAYEE_HIGH_VALUE": "same index, `to_account_id` is in its `INCLUDE`",
    "KYC_DAILY_LIMIT": "same index, `amount` is in its `INCLUDE`",
}
# Above every seeded threshold, so that no rule returns early.
AMOUNT = 10_000_000


@dataclass
class Timing:
    code: str
    wallet: str
    p50_ms: float
    p95_ms: float


async def bench(url: str, runs: int = RUNS) -> list[Timing]:
    out = []
    async with await AsyncConnection.connect(url, row_factory=dict_row) as conn:
        # by outgoing transfers: the longest history, and the median one
        cur = await conn.execute(
            "SELECT a.id, a.user_id, count(*) AS n FROM transfers t "
            "  JOIN accounts a ON a.id = t.from_account_id AND a.kind = 'user_wallet' "
            " GROUP BY a.id ORDER BY n DESC, a.id"
        )
        senders = await cur.fetchall()
        wallets = {"ordinary": senders[len(senders) // 2], "longest history": senders[0]}
        cur = await conn.execute("SELECT code, params FROM risk_rules ORDER BY code")
        params = {r["code"]: r["params"] for r in await cur.fetchall()}

        for label, w in wallets.items():
            # -1: a payee never paid before, the worst case for the new-payee probe
            payment = rules.Payment("p2p", w["id"], w["user_id"], -1, AMOUNT)
            # the daily limit only does its work for an unverified user
            await conn.execute(
                "UPDATE users SET kyc_status = 'pending' WHERE id = %s", (w["user_id"],)
            )
            for code, (_, check) in rules.CHECKS.items():
                samples = []
                for _run in range(runs):
                    started = time.perf_counter()
                    await check(conn, payment, params[code])
                    samples.append((time.perf_counter() - started) * 1000)
                cuts = statistics.quantiles(samples, n=20)
                out.append(Timing(code, label, statistics.median(samples), cuts[-1]))
        await conn.rollback()
    return out


def table(timings: list[Timing]) -> str:
    by_key = {(t.code, t.wallet): t for t in timings}
    lines = [
        "| Rule | Index | Ordinary wallet p50 / p95 | Longest history p50 / p95 |",
        "|---|---|---|---|",
    ]
    for code in rules.CHECKS:
        a, b = by_key[code, "ordinary"], by_key[code, "longest history"]
        lines.append(
            f"| `{code}` | {INDEX_USED[code]} | {a.p50_ms:.2f} / {a.p95_ms:.2f} ms "
            f"| {b.p50_ms:.2f} / {b.p95_ms:.2f} ms |"
        )
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--database-url", default=DEFAULT_URL, help="as the schema owner")
    ap.add_argument("--runs", type=int, default=RUNS)
    args = ap.parse_args()
    print(table(asyncio.run(bench(args.database_url, args.runs))))


if __name__ == "__main__":
    main()
