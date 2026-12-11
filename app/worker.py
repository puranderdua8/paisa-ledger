"""Background worker: runs scheduled jobs (reconciliation, LLM flag explanations, key cleanup).

Jobs are registered here as the milestones land; see docs and requirements.yaml (M4, M5).
"""

import asyncio
import logging
import signal

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from app import __version__
from app.config import get_settings
from app.db import close_pool, open_pool

log = logging.getLogger("paisa.worker")


async def nightly() -> None:
    log.info("nightly job tick (reconciliation lands in M4)")


async def main() -> None:
    s = get_settings()
    logging.basicConfig(level=s.log_level)
    await open_pool()
    scheduler = AsyncIOScheduler(timezone=s.scheduler_timezone)
    scheduler.add_job(
        nightly,
        CronTrigger.from_crontab(s.recon_cron, timezone=s.scheduler_timezone),
        id="nightly",
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    log.info(
        "worker %s started; nightly cron=%r tz=%s", __version__, s.recon_cron, s.scheduler_timezone
    )

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    scheduler.shutdown(wait=False)
    await close_pool()


if __name__ == "__main__":
    asyncio.run(main())
