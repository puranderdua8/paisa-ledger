"""Run the five checks in one snapshot and save what they find. Nothing is ever fixed.

1. BEGIN ISOLATION LEVEL REPEATABLE READ: every check sees the same committed data, so a
   payment that commits while the job runs cannot look like a mismatch.
2. Lock the job's row with FOR UPDATE NOWAIT. A second run fails at once instead of queuing.
3. Run the SQL in checks/, then link each symptom to the finding that causes it.
4. Insert the run and its findings, COMMIT.

If a check fails, that transaction is rolled back and the failure is recorded in its own.

One bad entry also moves the global totals and its account's derived balance. All of that
is saved, but `problem_count` counts root causes only: a finding that another one explains
carries `explained_by_mismatch_id`.
"""

import logging
from dataclasses import dataclass
from pathlib import Path

from psycopg import AsyncConnection, errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.config import get_settings

log = logging.getLogger("paisa.recon")

JOB = "reconciliation"
# File name order is run order: "01_global_balance.sql" -> ("global_balance", <sql>).
CHECKS: list[tuple[str, str]] = [
    (path.stem.split("_", 1)[1], path.read_text(encoding="utf-8"))
    for path in sorted((Path(__file__).parent / "checks").glob("*.sql"))
]


class AlreadyRunning(Exception):
    """Another reconciliation holds the job lock."""


@dataclass
class Finding:
    check_name: str
    entity_type: str
    entity_id: int | None
    expected: int
    actual: int
    details: dict
    explained_by: "Finding | None" = None
    id: int | None = None


async def run_checks(conn: AsyncConnection) -> list[Finding]:
    """The five checks on the caller's transaction. Reads only."""
    findings = []
    async with conn.cursor(row_factory=dict_row) as cur:
        for name, sql in CHECKS:
            await cur.execute(sql)
            findings += [Finding(check_name=name, **row) for row in await cur.fetchall()]
    link_symptoms(findings)
    return findings


def link_symptoms(findings: list[Finding]) -> None:
    """Point each derived mismatch at a broken transfer or orphan that accounts for it.

    A finding is only linked when the broken rows explain it exactly. Anything left over
    (a balance that was edited on top of a broken transfer, say) stays a root cause.
    """
    causes = [f for f in findings if f.check_name in ("transfer_balance", "orphans")]
    # account id -> (what the broken rows add up to, the biggest contributor)
    by_account: dict[int, list[tuple[int, Finding]]] = {}
    for cause in causes:
        for account_id, delta in cause.details.get("account_deltas", {}).items():
            by_account.setdefault(int(account_id), []).append((delta, cause))

    def explain(account_id: int) -> tuple[int, Finding | None]:
        parts = by_account.get(account_id, [])
        if not parts:
            return 0, None
        return sum(d for d, _ in parts), max(parts, key=lambda p: abs(p[0]))[1]

    for f in findings:
        if f.check_name == "stored_balance":
            # stored = derived + delta means the stored number is right and the entries are not
            delta, cause = explain(f.entity_id)
            if cause and f.actual - f.expected == delta:
                f.explained_by = cause
        elif f.check_name == "overdraft":
            delta, cause = explain(f.entity_id)
            if cause and f.actual + delta >= 0:
                f.explained_by = cause
        elif f.check_name == "global_balance":
            # total debits - total credits, as far as the broken rows go
            imbalance = [(sum(c.details.get("account_deltas", {}).values()), c) for c in causes]
            if causes and f.expected - f.actual == sum(i for i, _ in imbalance):
                f.explained_by = max(imbalance, key=lambda p: abs(p[0]))[1]


async def _save(conn: AsyncConnection, triggered_by: str, started_at, findings) -> int:
    problems = sum(f.explained_by is None for f in findings)
    cur = await conn.execute(
        "INSERT INTO recon_runs "
        "    (triggered_by, status, started_at, finding_count, problem_count) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (triggered_by, "mismatch" if findings else "ok", started_at, len(findings), problems),
    )
    run_id = (await cur.fetchone())["id"]
    # Root causes first, so that symptoms have an id to point at.
    for f in sorted(findings, key=lambda f: f.explained_by is not None):
        cur = await conn.execute(
            "INSERT INTO recon_mismatches (run_id, check_name, entity_type, entity_id, "
            "    expected, actual, details, explained_by_mismatch_id) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (
                run_id,
                f.check_name,
                f.entity_type,
                f.entity_id,
                f.expected,
                f.actual,
                Jsonb(f.details),
                f.explained_by.id if f.explained_by else None,
            ),
        )
        f.id = (await cur.fetchone())["id"]
    return run_id


async def reconcile(triggered_by: str, *, database_url: str | None = None) -> int:
    """Run once and return the id of the saved recon_runs row.

    It opens its own connection: the job needs REPEATABLE READ, and a long run should not
    occupy the pool that payments use.
    """
    url = database_url or get_settings().database_url
    async with await AsyncConnection.connect(url, autocommit=True, row_factory=dict_row) as conn:
        cur = await conn.execute("SELECT clock_timestamp() AS now")
        started_at = (await cur.fetchone())["now"]
        try:
            async with conn.transaction():
                await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                try:
                    await conn.execute(
                        "SELECT job_name FROM job_locks WHERE job_name = %s FOR UPDATE NOWAIT",
                        (JOB,),
                    )
                except errors.LockNotAvailable as exc:
                    raise AlreadyRunning from exc
                findings = await run_checks(conn)
                run_id = await _save(conn, triggered_by, started_at, findings)
        except AlreadyRunning:
            raise
        except Exception as exc:
            await conn.execute(
                "INSERT INTO recon_runs (triggered_by, status, started_at, error) "
                "VALUES (%s, 'errored', %s, %s)",
                (triggered_by, started_at, f"{type(exc).__name__}: {exc}"),
            )
            raise

    problems = sum(f.explained_by is None for f in findings)
    log.log(
        logging.ERROR if findings else logging.INFO,
        "reconciliation run %s: %s problem(s), %s finding(s)",
        run_id,
        problems,
        len(findings),
    )
    return run_id


async def load_run(conn: AsyncConnection, run_id: int) -> dict | None:
    cur = await conn.execute(
        "SELECT id, triggered_by, status, started_at, finished_at, finding_count, "
        "       problem_count, error "
        "  FROM recon_runs WHERE id = %s",
        (run_id,),
    )
    run = await cur.fetchone()
    if run is None:
        return None
    cur = await conn.execute(
        "SELECT id, check_name, entity_type, entity_id, expected, actual, details, "
        "       explained_by_mismatch_id "
        "  FROM recon_mismatches WHERE run_id = %s ORDER BY id",
        (run_id,),
    )
    return {**run, "mismatches": await cur.fetchall()}
