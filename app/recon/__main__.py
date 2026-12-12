"""`python -m app.recon`: reconcile once and print the report. Exits 1 if it finds anything."""

import asyncio
import json
import sys

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from app.config import get_settings
from app.recon.runner import AlreadyRunning, load_run, reconcile


async def main() -> int:
    try:
        run_id = await reconcile("cli")
    except AlreadyRunning:
        print("a reconciliation is already running", file=sys.stderr)
        return 2
    url = get_settings().database_url
    async with await AsyncConnection.connect(url, row_factory=dict_row) as conn:
        run = await load_run(conn, run_id)
    print(json.dumps(run, indent=2, default=str))
    return 1 if run["finding_count"] else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
