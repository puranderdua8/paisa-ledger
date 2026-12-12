"""The Milestone 2 acceptance test: many payments hit one wallet at the same instant."""

import asyncio
from collections import Counter

import pytest

from tests.dbutil import derived_balance, global_imbalance, stored_balance, transfers_from
from tests.helpers import make_wallet, pay

RUPEE = 100


@pytest.mark.req("M2.stampede", "R7")
@pytest.mark.repeat(20)
async def test_100_payments_of_10_rupees_from_500(client):
    source = await make_wallet(client, funds=500 * RUPEE)
    destination = await make_wallet(client)

    responses = await asyncio.gather(
        *(pay(client, source, destination, 10 * RUPEE) for _ in range(100))
    )

    assert Counter(r.status_code for r in responses) == {201: 50, 422: 50}
    assert {r.json()["code"] for r in responses if r.status_code == 422} == {"INSUFFICIENT_FUNDS"}
    assert stored_balance(source.id) == derived_balance(source.id) == 0
    assert stored_balance(destination.id) == derived_balance(destination.id) == 500 * RUPEE
    assert transfers_from(source.id) == 50
    assert global_imbalance() == 0


@pytest.mark.req("M2.row-locks")
async def test_payments_in_both_directions_do_not_deadlock(client):
    a = await make_wallet(client, funds=1000 * RUPEE)
    b = await make_wallet(client, funds=1000 * RUPEE)

    responses = await asyncio.gather(
        *(pay(client, a, b, RUPEE) for _ in range(50)),
        *(pay(client, b, a, RUPEE) for _ in range(50)),
    )

    # A deadlock would surface as a 500 from the request that Postgres aborted.
    assert Counter(r.status_code for r in responses) == {201: 100}
    assert stored_balance(a.id) == derived_balance(a.id) == 1000 * RUPEE
    assert stored_balance(b.id) == derived_balance(b.id) == 1000 * RUPEE
