"""Drive two real psql sessions step by step and record what each isolation level does.

Writes docs/isolation.md from the captured output, and fails if Postgres did not behave
the way the text says it does. Needs the compose database (`make db`):

    make isolation-lab

It works on two scratch tables in paisa_test and drops them afterwards.
"""

from __future__ import annotations

import queue
import subprocess
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "isolation.md"
PSQL = [
    "docker", "compose", "exec", "-T", "postgres",
    "sh", "-c", "exec psql -X -q -U ledger_owner -d paisa_test 2>&1",
]  # fmt: skip

SETUP = """
DROP TABLE IF EXISTS lab_wallets, lab_owners;
CREATE TABLE lab_owners (id int PRIMARY KEY, name text NOT NULL);
CREATE TABLE lab_wallets (
    id int PRIMARY KEY, owner_id int NOT NULL REFERENCES lab_owners, balance bigint NOT NULL);
INSERT INTO lab_owners VALUES (1, 'asha');
INSERT INTO lab_wallets VALUES (1, 1, 500), (2, 1, 500);
"""


class Session:
    def __init__(self, name: str, transcript: list[str]):
        self.name = name
        self.transcript = transcript
        self.lines: queue.Queue[str] = queue.Queue()
        self.steps = 0
        self.proc = subprocess.Popen(
            PSQL, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1
        )
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        for line in self.proc.stdout:
            self.lines.put(line.rstrip("\n"))

    def send(self, sql: str) -> None:
        self.steps += 1
        self.transcript.append(f"{self.name}=> {sql}")
        # \warn goes to stderr, so it arrives only after the statement has finished.
        self.proc.stdin.write(f"{sql}\n\\warn __done_{self.steps}__\n")
        self.proc.stdin.flush()

    def receive(self, timeout: float = 10) -> str:
        marker = f"__done_{self.steps}__"
        out = []
        while (line := self.lines.get(timeout=timeout)) != marker:
            if line.strip():
                out.append(line.rstrip())
        self.transcript.extend(out)
        return "\n".join(out)

    def run(self, sql: str) -> str:
        self.send(sql)
        return self.receive()

    def expect_blocked(self, sql: str) -> None:
        self.send(sql)
        try:
            line = self.lines.get(timeout=1.5)
        except queue.Empty:
            self.transcript.append(f"   ... session {self.name} is now waiting for a row lock ...")
            return
        raise AssertionError(f"session {self.name} was expected to block, got: {line}")

    def close(self) -> None:
        self.proc.stdin.close()
        self.proc.wait(timeout=10)


def check(condition: bool, what: str) -> None:
    if not condition:
        raise AssertionError(f"Postgres did not behave as documented: {what}")


def value(output: str) -> int:
    """The single number in a one-column, one-row psql result."""
    return int(output.splitlines()[-2].strip())


ONE = "SELECT balance FROM lab_wallets WHERE id = 1;"
TOTAL = (
    "SELECT sum(w.balance) FROM lab_owners o "
    "JOIN lab_wallets w ON w.owner_id = o.id WHERE o.name = 'asha';"
)


def lost_update(a: Session, b: Session) -> None:
    a.run("BEGIN ISOLATION LEVEL READ COMMITTED;")
    b.run("BEGIN ISOLATION LEVEL READ COMMITTED;")
    check(value(a.run(ONE)) == 500, "A reads 500")
    check(value(b.run(ONE)) == 500, "B reads 500")
    b.run("UPDATE lab_wallets SET balance = 500 - 100 WHERE id = 1;")
    b.run("COMMIT;")
    check(value(a.run(ONE)) == 400, "A sees B's commit inside its own transaction")
    a.run("UPDATE lab_wallets SET balance = 500 - 100 WHERE id = 1;")
    a.run("COMMIT;")
    check(value(a.run(ONE)) == 400, "B's withdrawal is lost")


def repeatable_read(a: Session, b: Session) -> None:
    a.run("BEGIN ISOLATION LEVEL REPEATABLE READ;")
    b.run("BEGIN ISOLATION LEVEL REPEATABLE READ;")
    check(value(a.run(ONE)) == 500, "A reads 500")
    b.run("UPDATE lab_wallets SET balance = balance - 100 WHERE id = 1;")
    b.run("COMMIT;")
    check(value(a.run(ONE)) == 500, "A still sees its snapshot")
    out = a.run("UPDATE lab_wallets SET balance = balance - 100 WHERE id = 1;")
    check("could not serialize access" in out, "A's update is refused")
    a.run("ROLLBACK;")


def two_wallet_spend(a: Session, b: Session, level: str) -> str:
    """Rule: asha's two wallets may not total less than zero. Each session spends 800."""
    a.run(f"BEGIN ISOLATION LEVEL {level};")
    b.run(f"BEGIN ISOLATION LEVEL {level};")
    check(value(a.run(TOTAL)) == 1000, "A sees 1000 in total")
    check(value(b.run(TOTAL)) == 1000, "B sees 1000 in total")
    a.run("UPDATE lab_wallets SET balance = balance - 800 WHERE id = 1;")
    b.run("UPDATE lab_wallets SET balance = balance - 800 WHERE id = 2;")
    a.run("COMMIT;")
    return b.run("COMMIT;")


def serializable(a: Session, b: Session) -> None:
    out = two_wallet_spend(a, b, "SERIALIZABLE")
    check("could not serialize access" in out, "B's commit is refused")
    check(value(a.run(TOTAL)) == 200, "only A's spend happened")


def repeatable_read_join(a: Session, b: Session) -> None:
    out = two_wallet_spend(a, b, "REPEATABLE READ")
    check("ERROR" not in out, "both commits succeed")
    check(value(a.run(TOTAL)) == -600, "the rule over the join is broken")


def row_locks(a: Session, b: Session) -> None:
    lock = "SELECT balance FROM lab_wallets WHERE id = 1 FOR UPDATE;"
    a.run("BEGIN ISOLATION LEVEL READ COMMITTED;")
    b.run("BEGIN ISOLATION LEVEL READ COMMITTED;")
    check(value(a.run(lock)) == 500, "A locks the row")
    b.expect_blocked(lock)
    a.run("UPDATE lab_wallets SET balance = balance - 100 WHERE id = 1;")
    a.run("COMMIT;")
    a.transcript.append("   ... A committed, so B's waiting SELECT now returns:")
    check(value(b.receive()) == 400, "B wakes up with the committed balance")
    b.run("UPDATE lab_wallets SET balance = balance - 100 WHERE id = 1;")
    b.run("COMMIT;")
    check(value(a.run(ONE)) == 300, "both withdrawals are kept")


CASES = [
    (
        "Read committed: a lost update",
        "Each statement sees whatever is committed when it starts. Both sessions read 500, "
        "decide in application code and write back `500 - 100`. A even sees B's commit on its "
        "second read, but the value it writes was computed before. 200 is withdrawn and the "
        "balance says 400.",
        lost_update,
    ),
    (
        "Repeatable read: the second writer is refused",
        "The whole transaction reads one snapshot. When A tries to update a row that changed "
        "after its snapshot, Postgres aborts A instead of overwriting. The caller has to retry "
        "the transaction.",
        repeatable_read,
    ),
    (
        "Serializable: write skew is detected",
        "The rule spans two rows: asha's wallets together may not go below zero. The sessions "
        "update different rows, so there is no write conflict, but Postgres tracks what each "
        "one read and aborts one of them.",
        serializable,
    ),
    (
        "Repeatable read with a join: write skew slips through",
        "The same script at repeatable read. Each session checks the rule with a join over "
        "both wallets, sees 1000 in its own snapshot and spends 800 from a different wallet. "
        "Both commit and the total ends at -600. A snapshot does not protect a rule computed "
        "from rows that someone else is changing.",
        repeatable_read_join,
    ),
    (
        "What we use: read committed with `SELECT ... FOR UPDATE`",
        "B's locking read waits for A to commit and then returns the new balance, not the one "
        "that was there when B started. No error and no retry: B simply queues.",
        row_locks,
    ),
]

INTRO = """# Isolation levels, observed

Generated by `scripts/isolation_lab.py` (`make isolation-lab`) from two live psql sessions,
`A` and `B`, against PostgreSQL 17. The script fails if the output stops matching the text.

The tables are a scratch copy of the problem: asha owns wallets 1 and 2 with 500 each, and
both are reset before every case.
"""

CONCLUSION = """
## What this means for the ledger

Every rule the transfer path enforces is about rows it can name in advance: the accounts it
moves money between. Locking those rows is enough, so it runs at read committed with
`FOR UPDATE`. A rule over rows that are not locked (like the two-wallet total above) would
need either a lock on a shared parent row or serializable with retries. See
[concurrency.md](concurrency.md) for the measured cost.
"""


def admin_sql(sql: str) -> None:
    subprocess.run(PSQL, cwd=ROOT, input=sql, text=True, check=True, capture_output=True)


def main() -> None:
    sections = [INTRO]
    try:
        for number, (title, explanation, case) in enumerate(CASES, 1):
            admin_sql(SETUP)
            transcript: list[str] = []
            a, b = Session("A", transcript), Session("B", transcript)
            try:
                case(a, b)
            finally:
                a.close()
                b.close()
            body = "\n".join(transcript)
            sections.append(f"## {number}. {title}\n\n{explanation}\n\n```text\n{body}\n```\n")
            print(f"✔ {title}")
    finally:
        admin_sql("DROP TABLE IF EXISTS lab_wallets, lab_owners;")
    DOC.write_text("\n".join(sections) + CONCLUSION, encoding="utf-8")
    print(f"wrote {DOC.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
