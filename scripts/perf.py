"""Measure the queries whose cost grows with the ledger.

    make perf        # about five minutes; needs the compose database (`make db`)

It builds a throwaway database `paisa_perf` with over a million ledger entries, runs
EXPLAIN (ANALYZE, BUFFERS) on each reconciliation check and on the statement query, with
and without the index in question, times each fraud rule and the write cost of the
indexes, and writes docs/performance.md. It fails if Postgres
did not behave the way the text says it does.
"""

from __future__ import annotations

import asyncio
import re
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import psycopg  # noqa: E402

from app.api.wallets import PAGE_BY_CURSOR, PAGE_BY_OFFSET  # noqa: E402
from app.recon.runner import CHECKS  # noqa: E402
from scripts import bench_rules, scratch_db, seed  # noqa: E402

DOC = ROOT / "docs" / "performance.md"
DB = "paisa_perf"
TRANSFERS = 520_000
WHALE = 150_000
TRANSFER_INDEX = "ledger_entries_transfer_idx"
# The query the deferred balance trigger runs for every transfer that is written.
TRIGGER_LOOKUP = (
    "SELECT count(*), count(DISTINCT direction) FROM ledger_entries WHERE transfer_id = %s"
)


SECONDARY_INDEXES = (
    "ledger_entries_account_time_idx",
    TRANSFER_INDEX,
    "transfers_from_time_idx",
    "transfers_held_idx",
    "transfer_status_history_transfer_idx",
)
INSERTS = 20_000


@dataclass
class Plan:
    text: str
    ms: float


def explain(conn, sql: str, params: tuple | None = None) -> Plan:
    statement = f"EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) {sql}"
    conn.execute(statement, params)  # once to warm the cache
    text = "\n".join(r[0] for r in conn.execute(statement, params).fetchall())
    return Plan(text, float(re.search(r"Execution Time: ([\d.]+) ms", text)[1]))


def without_index(conn, sql: str, params: tuple | None = None) -> Plan:
    with conn.transaction(force_rollback=True):
        conn.execute(f"DROP INDEX {TRANSFER_INDEX}")
        return explain(conn, sql, params)


def insert_seconds(conn, drop: tuple[str, ...]) -> float:
    """Time writing INSERTS payments (a transfer, its audit row, two entries), then undo."""
    with conn.transaction(force_rollback=True):
        conn.execute("SELECT set_config('app.actor', 'perf', true)")
        for index in drop:
            conn.execute(f"DROP INDEX {index}")
        started = time.perf_counter()
        conn.execute(
            "WITH w AS (SELECT array_agg(id ORDER BY id) AS ids FROM accounts "
            "            WHERE kind = 'user_wallet'), "
            "t AS (INSERT INTO transfers (type, status, amount, from_account_id, "
            "          to_account_id, initiated_by, posted_at) "
            "      SELECT 'p2p', 'posted', 100, w.ids[1 + g %% 1000], w.ids[1001 + g %% 1000], "
            "             'perf', now() FROM w, generate_series(1, %s) g "
            "      RETURNING id, amount, from_account_id, to_account_id) "
            "INSERT INTO ledger_entries (transfer_id, account_id, direction, amount) "
            "SELECT id, from_account_id, 'debit'::entry_direction, amount FROM t "
            "UNION ALL "
            "SELECT id, to_account_id, 'credit'::entry_direction, amount FROM t",
            (INSERTS,),
        )
        return time.perf_counter() - started


def block(title: str, plan: Plan) -> str:
    summary = f"<summary>{title} · {plan.ms:,.1f} ms</summary>"
    return f"<details>{summary}\n\n```\n{plan.text}\n```\n\n</details>\n"


def ms(value: float) -> str:
    return f"{value:,.2f} ms" if value < 10 else f"{value:,.0f} ms"


def measure() -> str:
    scratch_db.create(DB)
    started = time.perf_counter()
    seeded = seed.seed(scratch_db.owner_url(DB), transfers=TRANSFERS, whale=WHALE)
    print(f"seeded {seeded.entries:,} entries in {time.perf_counter() - started:.0f}s")

    with psycopg.connect(scratch_db.owner_url(DB), autocommit=True) as conn:
        conn.execute("VACUUM ANALYZE")
        conn.execute("SET jit = off")  # keeps the plans readable
        [version] = conn.execute("SHOW server_version").fetchone()
        [whale_entries] = conn.execute(
            "SELECT count(*) FROM ledger_entries WHERE account_id = %s", (seeded.whale_wallet_id,)
        ).fetchone()

        checks = {name: (explain(conn, sql), without_index(conn, sql)) for name, sql in CHECKS}

        [some_transfer] = conn.execute(
            "SELECT id FROM transfers ORDER BY id OFFSET %s LIMIT 1", (TRANSFERS // 2,)
        ).fetchone()
        lookup = explain(conn, TRIGGER_LOOKUP, (some_transfer,))
        lookup_bare = without_index(conn, TRIGGER_LOOKUP, (some_transfer,))

        wallet, depth, size = seeded.whale_wallet_id, 100_000, 20
        first = explain(conn, PAGE_BY_OFFSET, (wallet, size, 0))
        deep = explain(conn, PAGE_BY_OFFSET, (wallet, size, depth))
        last_seen = conn.execute(
            "SELECT created_at, id FROM ledger_entries WHERE account_id = %s "
            " ORDER BY created_at DESC, id DESC OFFSET %s LIMIT 1",
            (wallet, depth - 1),
        ).fetchone()
        keyset = explain(conn, PAGE_BY_CURSOR, (wallet, *last_seen, size))
        same = conn.execute(PAGE_BY_OFFSET, (wallet, size, depth)).fetchall()
        assert same == conn.execute(PAGE_BY_CURSOR, (wallet, *last_seen, size)).fetchall()

        # alternate, so that neither case always runs on the more bloated tables
        with_indexes, bare_indexes = [], []
        for _ in range(5):
            with_indexes.append(insert_seconds(conn, ()))
            bare_indexes.append(insert_seconds(conn, SECONDARY_INDEXES))
        indexed, unindexed = statistics.median(with_indexes), statistics.median(bare_indexes)

    rule_times = asyncio.run(bench_rules.bench(scratch_db.owner_url(DB)))

    # The claims made below.
    for name in ("global_balance", "stored_balance", "overdraft", "orphans"):
        assert "Seq Scan on ledger_entries" in checks[name][0].text, name
        assert TRANSFER_INDEX not in checks[name][0].text, name
    assert TRANSFER_INDEX in checks["transfer_balance"][0].text
    for name, (with_, bare) in checks.items():
        assert bare.ms < max(2 * with_.ms, with_.ms + 100), name
    assert "Seq Scan" in lookup_bare.text and TRANSFER_INDEX in lookup.text
    assert lookup_bare.ms > 50 * lookup.ms
    assert "ledger_entries_account_time_idx" in keyset.text and keyset.ms * 20 < deep.ms
    assert "Seq Scan on ledger_entries" in deep.text and "external merge" in deep.text
    assert indexed > unindexed

    rows = "\n".join(
        f"| {n}. `{name}` | {ms(with_.ms)} | {ms(bare.ms)} | "
        f"{'yes' if TRANSFER_INDEX in with_.text else 'no'} |"
        for n, (name, (with_, bare)) in enumerate(checks.items(), 1)
    )
    total = sum(with_.ms for with_, _ in checks.values())
    plans = "\n".join(
        block(f"Check {n}: {name}", with_) for n, (name, (with_, _)) in enumerate(checks.items(), 1)
    )
    orphans_bare = block("Check 5 without the transfer_id index", checks["orphans"][1])

    return f"""# Performance

Generated by `make perf` ([scripts/perf.py](../scripts/perf.py)). Do not edit by hand.

PostgreSQL {version}, in Docker on a developer laptop, with `jit` off and a warm cache.
The data set is {seeded.transfers:,} transfers and **{seeded.entries:,} ledger entries**
across {len(seeded.wallet_ids):,} wallets. One "whale" wallet has {whale_entries:,}
entries. Every plan is `EXPLAIN (ANALYZE, BUFFERS)` output. Times will differ on other
hardware; the shape of each plan is the point.

## Reconciliation checks

| Check | With `{TRANSFER_INDEX}` | Without it | Uses it |
|---|---|---|---|
{rows}

All five take {total / 1000:.1f} s together.

**Which need an index?** None of them needs one. Each check asks a question about every
row, so it has to read every row, and dropping the `transfer_id` index does not make any of
them meaningfully slower. Checks 1, 3, 4 and 5 read the ledger with a `Seq Scan` and hash or
sort it. Check 2 does use the index when it is there, to merge-join entries to transfers in
`transfer_id` order, but a hash join does the same job just as fast.

Check 5 is worth a note on how it is written. `NOT EXISTS (transfer) OR NOT EXISTS
(account)` reads naturally, but an `OR` of subqueries cannot be turned into a join, so
Postgres would probe `transfers` once for each entry. Written as two outer joins, it joins
once.

The `transfer_id` index earns its place elsewhere. The deferred trigger that proves a
transfer balances looks up that transfer's entries at every COMMIT that writes money:

| Lookup of one transfer's entries | Time |
|---|---|
| with the index | {ms(lookup.ms)} |
| without it | {ms(lookup_bare.ms)} |

Without it, every payment would scan the whole ledger while holding its wallet locks.

The job runs at night in a `REPEATABLE READ` transaction: it takes no row locks on money
tables, so payments continue while it reads. Its cost grows linearly with the ledger. The
next step, when that matters, is to check only entries since the last clean run and keep a
running balance per account.

{plans}
{orphans_bare}
## Statement pagination: OFFSET 100000 against a cursor

Page of {size} entries, {depth:,} entries down the whale wallet's statement. Both queries
return the same rows.

| Query | Time |
|---|---|
| first page (`OFFSET 0`) | {ms(first.ms)} |
| `OFFSET 100000` | {ms(deep.ms)} |
| cursor (keyset) at the same place | {ms(keyset.ms)} |

`OFFSET` has no way to jump: every row before the page has to be produced and then thrown
away. At this depth Postgres does not even walk the statement index. The plan below reads the
whole ledger, sorts the wallet's history on disk and joins it to `transfers`, then discards
the first {depth:,} rows. The cost grows with the page number and with the history. A cursor
holds the `(created_at, id)` of the last row seen, and `(created_at, id) < (…)` is a range
condition on `ledger_entries(account_id, created_at DESC, id DESC)`, so the index scan
starts at the right place and reads {size} rows. It also does not skip or repeat rows when
new entries arrive between pages. `OFFSET` stays in the API for simple page numbers;
`next_cursor` is the one to use for walking a history.

{block("First page", first)}
{block(f"OFFSET {depth}", deep)}
{block("Cursor at the same depth", keyset)}
## Fraud rule cost

Time one rule adds to a transfer, over {bench_rules.RUNS} runs of its query, client round
trip included. These run while the wallet rows are locked, so they also lengthen the queue
on a busy wallet. The amount is above every threshold and the payee is new, so no rule
returns early; the daily limit is measured for an unverified user.

{bench_rules.table(rule_times)}

`VELOCITY` and `KYC_DAILY_LIMIT` read only a time range of the index, so a long history does
not slow them down. `NEW_PAYEE_HIGH_VALUE` looks for any earlier payment to that payee, and
for a payee never paid before it has to pass every entry of the sender. It only runs above
its threshold. An index on `(from_account_id, to_account_id)` would fix that, at the write
cost measured below; it is not worth one yet. Fetching the enabled rules adds one more small
query.

## Index write cost

{INSERTS:,} payments written in one statement (a transfer, its audit row and two entries
each) into the loaded tables, median of 5:

| Secondary indexes | Time | Payments per second |
|---|---|---|
| all {len(SECONDARY_INDEXES)} in place | {ms(indexed * 1000)} | {INSERTS / indexed:,.0f} |
| dropped | {ms(unindexed * 1000)} | {INSERTS / unindexed:,.0f} |

The indexes cost {indexed / unindexed - 1:.0%} more time to write. Primary keys, unique
constraints, foreign keys and triggers are in place in both rows. That price buys the
statement page, the balance check at every COMMIT, the fraud rules and the review queue;
without the `transfer_id` index alone, the lookup above is {lookup_bare.ms / lookup.ms:,.0f}
times slower."""


def main() -> None:
    DOC.write_text(measure(), encoding="utf-8")
    scratch_db.drop(DB)  # a million rows: not worth keeping
    print(f"wrote {DOC.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
