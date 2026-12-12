"""Milestone 2: what the row locks do, observed with a second transaction in the way."""

import asyncio
import os

import psycopg
import pytest
from psycopg import errors

from app.db import get_pool
from app.ledger import transfer_service
from tests.dbutil import derived_balance, stored_balance, transfers_from
from tests.helpers import make_wallet, pay

pytestmark = pytest.mark.req("M2.row-locks")


async def wait_until_blocked(task: asyncio.Task) -> None:
    """Return once some backend of the app role is waiting for a lock."""
    # Connect as the app role: Postgres only shows wait events for your own role's sessions.
    async with await psycopg.AsyncConnection.connect(
        os.environ["DATABASE_URL"], autocommit=True
    ) as conn:
        for _ in range(200):
            cur = await conn.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
            if (await cur.fetchone())[0]:
                return
            assert not task.done(), "the payment did not wait for the lock"
            await asyncio.sleep(0.01)
    raise AssertionError("nothing ever waited for a lock")


async def test_second_payment_waits_and_sees_the_new_balance(client):
    source = await make_wallet(client, funds=1000)
    destination = await make_wallet(client)

    async with get_pool().connection() as holder, holder.transaction():
        # Spends everything but does not commit yet.
        await transfer_service.pay(
            holder,
            user_id=source.user_id,
            from_wallet_id=source.id,
            to_wallet_id=destination.id,
            amount=1000,
        )
        second = asyncio.create_task(pay(client, source, destination, 1000))
        await wait_until_blocked(second)

    response = await second
    assert response.json()["code"] == "INSUFFICIENT_FUNDS"
    assert stored_balance(source.id) == derived_balance(source.id) == 0
    assert transfers_from(source.id) == 1


async def test_accounts_are_locked_lowest_id_first(client):
    low = await make_wallet(client)
    high = await make_wallet(client, funds=1000)
    assert low.id < high.id

    async with await psycopg.AsyncConnection.connect(os.environ["DATABASE_URL"]) as holder:
        await holder.execute("SELECT 1 FROM accounts WHERE id = %s FOR UPDATE", (low.id,))
        # Pays from the higher id to the lower one: it must still ask for the lower one
        # first, and so hold nothing while it waits.
        payment = asyncio.create_task(pay(client, high, low, 1000))
        await wait_until_blocked(payment)
        async with await psycopg.AsyncConnection.connect(os.environ["DATABASE_URL"]) as probe:
            try:
                await probe.execute(
                    "SELECT 1 FROM accounts WHERE id = %s FOR UPDATE NOWAIT", (high.id,)
                )
            except errors.LockNotAvailable:
                pytest.fail("the higher account was locked before the lower one")
            await probe.rollback()
        await holder.rollback()

    assert (await payment).status_code == 201


async def test_lock_timeout_returns_busy_and_moves_nothing(client, monkeypatch):
    monkeypatch.setattr(transfer_service, "LOCK_TIMEOUT", "100ms")
    source = await make_wallet(client, funds=1000)
    destination = await make_wallet(client)

    async with await psycopg.AsyncConnection.connect(os.environ["DATABASE_URL"]) as holder:
        await holder.execute("SELECT 1 FROM accounts WHERE id = %s FOR UPDATE", (source.id,))
        response = await pay(client, source, destination, 1000)
        await holder.rollback()

    assert response.status_code == 409
    assert response.json()["code"] == "WALLET_BUSY"
    assert stored_balance(source.id) == 1000
