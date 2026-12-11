"""Commit hygiene guard: Conventional Commits, no attribution trailers, no stray agent notes.

Usage:
    python scripts/check_commits.py --message-file .git/COMMIT_EDITMSG   # commit-msg hook
    python scripts/check_commits.py --range origin/main..HEAD            # CI
    python scripts/check_commits.py --tree                               # tracked files
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import PurePosixPath

TYPES = "feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert"
SUBJECT = re.compile(rf"^({TYPES})(\([a-z0-9._/-]+\))?!?: \S.{{0,70}}$")
ALLOWED_SUBJECTS = re.compile(r"^(Merge |Revert \")")
ATTRIBUTION = re.compile(
    r"co-authored-by|generated with|\bclaude\b|chatgpt|copilot|🤖", re.IGNORECASE
)
FORBIDDEN_FILES = {"AGENTS.md", "CLAUDE.md", "PLAN.md", "PROGRESS.md", "DECISIONS.md"}
FORBIDDEN_DIRS = (".claude/", ".cursor/", "paisa-ledger-notes/")


def check_message(sha: str, message: str) -> list[str]:
    errors = []
    lines = message.strip().splitlines()
    subject = lines[0] if lines else ""
    if not (SUBJECT.match(subject) or ALLOWED_SUBJECTS.match(subject)):
        errors.append(
            f"{sha}: subject is not a Conventional Commit (<type>(<scope>): <summary>, "
            f"<= 72 chars): {subject!r}"
        )
    for line in lines:
        if ATTRIBUTION.search(line):
            errors.append(f"{sha}: attribution / AI mention not allowed: {line.strip()!r}")
    return errors


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--message-file")
    g.add_argument("--range")
    g.add_argument("--tree", action="store_true")
    args = ap.parse_args()

    errors: list[str] = []
    if args.message_file:
        with open(args.message_file, encoding="utf-8") as fh:
            text = fh.read()
        text = "\n".join(line for line in text.splitlines() if not line.startswith("#"))
        errors += check_message("message", text)
    elif args.range:
        shas = git("rev-list", "--no-merges", args.range).split()
        for sha in shas:
            errors += check_message(sha[:8], git("log", "-1", "--format=%B", sha))
        print(f"checked {len(shas)} commit(s) in {args.range}")
    else:
        for path in git("ls-files").splitlines():
            if PurePosixPath(path).name in FORBIDDEN_FILES or path.startswith(FORBIDDEN_DIRS):
                errors.append(f"agent notes must not be committed: {path}")

    for e in errors:
        print(f"✘ {e}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
