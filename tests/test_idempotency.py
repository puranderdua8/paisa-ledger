"""Milestone 3: retrying a POST with the same Idempotency-Key never does the work twice."""

import asyncio
import os
import uuid

import psycopg
import pytest

from app import idempotency
from app.ledger import transfer_service
from tests.dbutil import derived_balance, query, stored_balance, transfers_from
from tests.helpers import ADMIN, balance, idem, make_user, make_wallet, pay

pytestmark = pytest.mark.req("R8")


def body(source, destination, amount: int, **extra) -> dict:
    return {
        "from_wallet_id": source.id,
        "to_wallet_id": destination.id,
        "amount_paise": amount,
        **extra,
    }


def answer(response) -> tuple[int, bytes]:
    return response.status_code, response.content


def saved_keys(headers: dict) -> list[tuple]:
    return query(
        "SELECT scope, status, response_code, transfer_id FROM idempotency_keys WHERE key = %s",
        headers["Idempotency-Key"],
    )


async def funded_pair(client, funds: int = 10_000):
    return await make_wallet(client, funds=funds), await make_wallet(client)


@pytest.mark.req("M3.replay")
async def test_same_request_five_times_makes_one_transfer(client):
    a, b = await funded_pair(client)
    headers = idem(a.auth)

    responses = [
        await client.post("/transfers", json=body(a, b, 500), headers=headers) for _ in range(5)
    ]

    assert responses[0].status_code == 201
    assert len({answer(r) for r in responses}) == 1
    assert transfers_from(a.id) == 1
    assert (await balance(client, a), await balance(client, b)) == (9_500, 500)
    assert saved_keys(headers) == [
        (f"user:{a.user_id}", "completed", 201, responses[0].json()["id"])
    ]


@pytest.mark.req("M3.parallel")
@pytest.mark.repeat(5)
async def test_same_key_ten_times_in_parallel_makes_one_transfer(client):
    a, b = await funded_pair(client)
    headers = idem(a.auth)

    responses = await asyncio.gather(
        *(client.post("/transfers", json=body(a, b, 500), headers=headers) for _ in range(10))
    )

    assert responses[0].status_code == 201
    assert len({answer(r) for r in responses}) == 1
    assert transfers_from(a.id) == 1
    assert stored_balance(a.id) == derived_balance(a.id) == 9_500


@pytest.mark.req("M3.mismatch")
async def test_same_key_with_another_amount_is_refused(client):
    a, b = await funded_pair(client)
    headers = idem(a.auth)
    first = await client.post("/transfers", json=body(a, b, 500), headers=headers)

    changed = await client.post("/transfers", json=body(a, b, 501), headers=headers)
    again = await client.post("/transfers", json=body(a, b, 500), headers=headers)

    assert (changed.status_code, changed.json()["code"]) == (422, "IDEMPOTENCY_KEY_REUSED")
    assert transfers_from(a.id) == 1
    assert stored_balance(a.id) == 9_500
    # The refusal does not replace the saved response.
    assert answer(again) == answer(first)


@pytest.mark.req("M3.mismatch")
async def test_same_key_on_another_endpoint_is_refused(client):
    a = await make_wallet(client, funds=10_000)
    headers = idem(a.auth)
    await client.post(f"/wallets/{a.id}/topup", json={"amount_paise": 100}, headers=headers)

    r = await client.post(f"/wallets/{a.id}/withdraw", json={"amount_paise": 100}, headers=headers)

    assert (r.status_code, r.json()["code"]) == (422, "IDEMPOTENCY_KEY_REUSED")
    assert stored_balance(a.id) == 10_100


async def test_a_retry_may_reorder_fields_and_spell_out_defaults(client):
    a, b = await funded_pair(client)
    headers = idem(a.auth)
    first = await client.post("/transfers", json=body(a, b, 500), headers=headers)

    reordered = dict(reversed(list(body(a, b, 500, note=None).items())))
    again = await client.post("/transfers", json=reordered, headers=headers)

    assert answer(again) == answer(first)


async def test_a_business_failure_is_replayed_even_after_funds_arrive(client):
    a, b = await funded_pair(client, funds=100)
    headers = idem(a.auth)
    first = await client.post("/transfers", json=body(a, b, 500), headers=headers)

    await client.post(f"/wallets/{a.id}/topup", json={"amount_paise": 900}, headers=idem(a.auth))
    again = await client.post("/transfers", json=body(a, b, 500), headers=headers)

    assert (first.status_code, first.json()["code"]) == (422, "INSUFFICIENT_FUNDS")
    assert answer(again) == answer(first)
    assert transfers_from(a.id) == 0
    assert stored_balance(a.id) == 1_000
    assert saved_keys(headers) == [(f"user:{a.user_id}", "completed", 422, None)]


async def test_keys_belong_to_their_caller(client):
    a, b = await funded_pair(client)
    c, d = await funded_pair(client)
    key = str(uuid.uuid4())

    first = await client.post(
        "/transfers", json=body(a, b, 1), headers={**a.auth, "Idempotency-Key": key}
    )
    other = await client.post(
        "/transfers", json=body(c, d, 2), headers={**c.auth, "Idempotency-Key": key}
    )

    assert (first.status_code, other.status_code) == (201, 201)
    assert first.json()["id"] != other.json()["id"]


async def test_withdrawal_and_its_fee_happen_once(client):
    a = await make_wallet(client, funds=10_000)
    headers = idem(a.auth)

    responses = [
        await client.post(f"/wallets/{a.id}/withdraw", json={"amount_paise": 100}, headers=headers)
        for _ in range(2)
    ]

    assert answer(responses[0]) == answer(responses[1])
    assert transfers_from(a.id) == 2  # the withdrawal and the fee
    assert stored_balance(a.id) == 10_000 - 100 - 500


async def test_reversal_is_replayed_not_repeated(client):
    a, b = await funded_pair(client)
    original = (await pay(client, a, b, 500)).json()["id"]
    headers = idem(ADMIN)
    url = f"/admin/transfers/{original}/reverse"

    first = await client.post(url, headers=headers)
    again = await client.post(url, json={}, headers=headers)

    assert first.status_code == 201
    assert answer(again) == answer(first)
    assert stored_balance(a.id) == 10_000
    assert saved_keys(headers) == [("admin", "completed", 201, first.json()["id"])]


async def test_creating_a_user_and_wallet_is_replayed(client):
    tag = uuid.uuid4()
    user = {
        "name": "Meera",
        "email": f"{tag.hex}@example.com",
        "phone": f"+91{tag.int % 10**12:012d}",
    }
    headers = idem()
    users = [await client.post("/users", json=user, headers=headers) for _ in range(2)]
    user_id = users[0].json()["id"]

    headers = idem({"X-User-Id": str(user_id)})
    url = f"/users/{user_id}/wallets"
    wallets = [await client.post(url, json={"label": "main"}, headers=headers) for _ in range(2)]

    for pair in (users, wallets):
        assert pair[0].status_code == 201
        assert answer(pair[0]) == answer(pair[1])


# --- the header ---------------------------------------------------------------


@pytest.mark.req("M3.header")
async def test_every_post_refuses_a_request_without_a_key(app, client):
    paths = [p for p, ops in app.openapi()["paths"].items() if "post" in ops]
    assert len(paths) >= 6

    for path in paths:
        url = path.replace("{user_id}", "1").replace("{wallet_id}", "1")
        url = url.replace("{transfer_id}", "1")
        r = await client.post(url, json={}, headers={**ADMIN, "X-User-Id": "1"})
        assert (r.status_code, r.json()["code"]) == (400, "IDEMPOTENCY_KEY_REQUIRED"), path


@pytest.mark.req("M3.header")
@pytest.mark.parametrize("key", ["", "abc", "1234", "g" * 36, f"{{{uuid.uuid4()}}}"])
async def test_the_key_must_be_a_uuid(client, key):
    a, b = await funded_pair(client)

    r = await client.post(
        "/transfers", json=body(a, b, 1), headers={**a.auth, "Idempotency-Key": key}
    )

    assert (r.status_code, r.json()["code"]) == (400, "IDEMPOTENCY_KEY_INVALID")
    assert transfers_from(a.id) == 0


async def test_an_unknown_caller_stores_nothing(client):
    a, b = await funded_pair(client)
    headers = idem({"X-User-Id": str(10**15)})

    r = await client.post("/transfers", json=body(a, b, 1), headers=headers)

    assert (r.status_code, r.json()["code"]) == (404, "USER_NOT_FOUND")
    assert saved_keys(headers) == []


# --- failures and twins in flight ----------------------------------------------


async def test_a_crash_leaves_no_key_so_the_retry_runs(client, monkeypatch):
    a, b = await funded_pair(client)
    headers = idem(a.auth)
    real_post = transfer_service._move_money

    async def post_then_crash(*args, **kwargs):
        await real_post(*args, **kwargs)
        raise RuntimeError("crash after the money was written, before COMMIT")

    with monkeypatch.context() as patch:
        patch.setattr(transfer_service, "_move_money", post_then_crash)
        crashed = await client.post("/transfers", json=body(a, b, 500), headers=headers)

    assert crashed.status_code == 500
    assert saved_keys(headers) == []
    assert stored_balance(a.id) == derived_balance(a.id) == 10_000

    retried = await client.post("/transfers", json=body(a, b, 500), headers=headers)

    assert retried.status_code == 201
    assert transfers_from(a.id) == 1


async def test_a_busy_wallet_is_not_saved_against_the_key(client, monkeypatch):
    monkeypatch.setattr(transfer_service, "LOCK_TIMEOUT", "100ms")
    a, b = await funded_pair(client)
    headers = idem(a.auth)

    async with await psycopg.AsyncConnection.connect(os.environ["DATABASE_URL"]) as holder:
        await holder.execute("SELECT 1 FROM accounts WHERE id = %s FOR UPDATE", (a.id,))
        busy = await client.post("/transfers", json=body(a, b, 500), headers=headers)
        await holder.rollback()
    retried = await client.post("/transfers", json=body(a, b, 500), headers=headers)

    assert (busy.status_code, busy.json()["code"]) == (409, "WALLET_BUSY")
    assert retried.status_code == 201


async def test_a_twin_that_waits_too_long_is_told_to_retry(client, monkeypatch):
    monkeypatch.setattr(idempotency, "KEY_WAIT_TIMEOUT", "100ms")
    a = await make_wallet(client)
    headers = idem()
    user = {"name": "Twin", "email": f"{uuid.uuid4().hex}@example.com", "phone": "+919999999999"}

    # Stands in for the first request: it has claimed the key but not committed.
    async with await psycopg.AsyncConnection.connect(os.environ["DATABASE_URL"]) as holder:
        await holder.execute(
            "INSERT INTO idempotency_keys (scope, key, method, path, request_hash) "
            "VALUES ('public', %s, 'POST', '/users', repeat('0', 64))",
            (headers["Idempotency-Key"],),
        )
        r = await client.post("/users", json=user, headers=headers)
        await holder.rollback()

    assert (r.status_code, r.json()["code"]) == (409, "IDEMPOTENCY_KEY_IN_PROGRESS")
    assert r.headers["Retry-After"] == "1"
    assert await balance(client, a) == 0


async def test_a_not_found_result_is_saved_and_replayed(client):
    """A 404 is a result like any other: it is saved and replayed."""
    user_id = await make_user(client)
    headers = idem({"X-User-Id": str(user_id)})
    url = f"/wallets/{10**15}/topup"

    first = await client.post(url, json={"amount_paise": 1}, headers=headers)
    again = await client.post(url, json={"amount_paise": 1}, headers=headers)

    assert (first.status_code, first.json()["code"]) == (404, "WALLET_NOT_FOUND")
    assert answer(again) == answer(first)
