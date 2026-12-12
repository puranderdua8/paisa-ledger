"""Milestone 4: running reconciliation on demand, on a schedule, and the key cleanup."""

import asyncio
import os
import uuid

import psycopg
import pytest

from app import worker
from app.config import get_settings
from tests.dbutil import query
from tests.helpers import ADMIN, idem

pytestmark = pytest.mark.req("M4.schedule")

RUN = "/admin/reconciliation/run"


async def test_admin_can_run_and_fetch_a_report(client):
    headers = idem(ADMIN)
    r = await client.post(RUN, headers=headers)
    assert r.status_code == 201, r.text
    run = r.json()
    assert run["triggered_by"] == "admin"
    assert run["finding_count"] == len(run["mismatches"])

    fetched = await client.get(f"/admin/reconciliation/runs/{run['id']}", headers=ADMIN)
    assert fetched.status_code == 200
    assert fetched.json() == run

    replay = await client.post(RUN, headers=headers)
    assert replay.content == r.content
    assert query("SELECT count(*) FROM recon_runs WHERE id > %s", run["id"]) == [(0,)]


async def test_reconciliation_routes_need_the_admin_token(client):
    assert (await client.post(RUN, headers=idem())).status_code == 401
    assert (await client.get("/admin/reconciliation/runs/1")).status_code == 401


async def test_unknown_run_is_404(client):
    r = await client.get("/admin/reconciliation/runs/999999999", headers=ADMIN)
    assert (r.status_code, r.json()["code"]) == (404, "RECON_RUN_NOT_FOUND")


@pytest.mark.req("M4.single-run")
async def test_a_busy_job_answers_409_and_leaves_the_key_free(client):
    headers = idem(ADMIN)
    async with await psycopg.AsyncConnection.connect(os.environ["OWNER_DATABASE_URL"]) as holder:
        await holder.execute("SELECT 1 FROM job_locks WHERE job_name = 'reconciliation' FOR UPDATE")
        r = await client.post(RUN, headers=headers)
        await holder.rollback()
    assert (r.status_code, r.json()["code"]) == (409, "RECON_ALREADY_RUNNING")
    assert r.headers["Retry-After"] == "5"
    assert (await client.post(RUN, headers=headers)).status_code == 201


def test_the_job_is_scheduled_nightly_in_india_time():
    scheduler = worker.build_scheduler(get_settings())
    [job] = scheduler.get_jobs()
    assert job.func is worker.nightly
    assert str(job.trigger.timezone) == "Asia/Kolkata"
    assert "hour='2', minute='0'" in str(job.trigger)


def old_key(age: str) -> str:
    key = str(uuid.uuid4())
    with psycopg.connect(os.environ["OWNER_DATABASE_URL"], autocommit=True) as conn:
        conn.execute(
            "INSERT INTO idempotency_keys (scope, key, method, path, request_hash, status, "
            "    response_code, response_body, created_at) "
            "VALUES ('admin', %s, 'POST', '/x', %s, 'completed', 201, '{}', "
            "        now() - %s::interval)",
            (key, "0" * 64, age),
        )
    return key


@pytest.mark.req("M3.cleanup")
async def test_the_nightly_job_reconciles_and_drops_keys_older_than_24h(client):
    expired, recent = old_key("25 hours"), old_key("23 hours")
    [(last_run,)] = query("SELECT coalesce(max(id), 0) FROM recon_runs")

    await worker.nightly()

    assert query("SELECT count(*) FROM idempotency_keys WHERE key = %s", expired) == [(0,)]
    assert query("SELECT count(*) FROM idempotency_keys WHERE key = %s", recent) == [(1,)]
    assert query("SELECT triggered_by FROM recon_runs WHERE id > %s", last_run) == [("scheduler",)]


@pytest.mark.req("M3.cleanup")
async def test_a_skipped_reconciliation_does_not_stop_the_cleanup(client):
    expired = old_key("25 hours")
    async with await psycopg.AsyncConnection.connect(os.environ["OWNER_DATABASE_URL"]) as holder:
        await holder.execute("SELECT 1 FROM job_locks WHERE job_name = 'reconciliation' FOR UPDATE")
        await asyncio.wait_for(worker.nightly(), timeout=10)
        await holder.rollback()
    assert query("SELECT count(*) FROM idempotency_keys WHERE key = %s", expired) == [(0,)]
