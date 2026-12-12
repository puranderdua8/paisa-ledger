"""Top-up, payment, withdrawal and reversal through the API."""

import asyncio
from collections import Counter

import pytest

from tests.dbutil import derived_balance, query, stored_balance, transfers_from
from tests.helpers import ADMIN, balance, idem, make_user, make_wallet, pay, top_up

FEE = 500


def history(transfer_id: int) -> list[tuple]:
    return query(
        "SELECT from_status::text, to_status::text, changed_by, reason "
        "FROM transfer_status_history WHERE transfer_id = %s ORDER BY id",
        transfer_id,
    )


def assert_books(*wallets) -> None:
    for w in wallets:
        assert stored_balance(w.id) == derived_balance(w.id)


async def reverse(client, transfer_id: int, **body):
    return await client.post(
        f"/admin/transfers/{transfer_id}/reverse", json=body, headers=idem(ADMIN)
    )


async def withdraw(client, wallet, amount: int):
    return await client.post(
        f"/wallets/{wallet.id}/withdraw", json={"amount_paise": amount}, headers=idem(wallet.auth)
    )


@pytest.mark.req("R4", "R5")
async def test_top_up_then_pay(client):
    a, b = await make_wallet(client, funds=10_000), await make_wallet(client)

    r = await pay(client, a, b, 2_500, note="lunch")

    assert r.status_code == 201
    body = r.json()
    assert (body["type"], body["status"], body["amount_paise"]) == ("p2p", "posted", 2_500)
    assert (body["from_wallet_id"], body["to_wallet_id"]) == (a.id, b.id)
    assert (await balance(client, a), await balance(client, b)) == (7_500, 2_500)
    assert history(body["id"]) == [(None, "posted", f"user:{a.user_id}", None)]
    assert_books(a, b)
    seen_by_payee = await client.get(f"/transfers/{body['id']}", headers=b.auth)
    assert seen_by_payee.json() == body


@pytest.mark.req("R4")
async def test_withdrawal_charges_a_linked_fee(client):
    w = await make_wallet(client, funds=10_000)

    r = await withdraw(client, w, 4_000)

    assert r.status_code == 201
    body = r.json()
    assert (body["type"], body["amount_paise"]) == ("withdrawal", 4_000)
    assert (body["fee"]["type"], body["fee"]["amount_paise"]) == ("fee", FEE)
    assert body["fee"]["parent_transfer_id"] == body["id"]
    assert await balance(client, w) == 10_000 - 4_000 - FEE
    assert_books(w)


@pytest.mark.req("R7")
async def test_withdrawal_must_cover_the_fee_too(client):
    w = await make_wallet(client, funds=1_000)

    r = await withdraw(client, w, 1_000)

    assert (r.status_code, r.json()["code"]) == (422, "INSUFFICIENT_FUNDS")
    assert await balance(client, w) == 1_000
    assert transfers_from(w.id) == 0


@pytest.mark.req("R7")
async def test_overspending_leaves_no_trace(client):
    a, b = await make_wallet(client, funds=100), await make_wallet(client)

    r = await pay(client, a, b, 101)

    assert (r.status_code, r.json()["code"]) == (422, "INSUFFICIENT_FUNDS")
    assert transfers_from(a.id) == 0
    assert (stored_balance(a.id), derived_balance(a.id)) == (100, 100)


@pytest.mark.req("A1")
async def test_only_the_owner_can_spend_or_look(client):
    a, b = await make_wallet(client, funds=1_000), await make_wallet(client)
    stranger = await make_wallet(client)

    spend = await client.post(
        "/transfers",
        json={"from_wallet_id": a.id, "to_wallet_id": b.id, "amount_paise": 1},
        headers=idem(b.auth),
    )
    look = await client.get(f"/wallets/{a.id}/balance", headers=b.auth)
    statement = await client.get(f"/wallets/{a.id}/statement", headers=b.auth)
    fill = await client.post(
        f"/wallets/{a.id}/topup", json={"amount_paise": 1}, headers=idem(b.auth)
    )
    transfer_id = (await pay(client, a, b, 1)).json()["id"]
    peek = await client.get(f"/transfers/{transfer_id}", headers=stranger.auth)
    anonymous = await client.get(f"/wallets/{a.id}/balance")

    assert [r.status_code for r in (spend, look, statement, fill, peek)] == [404] * 5
    assert anonymous.status_code == 401
    assert stored_balance(a.id) == 999


@pytest.mark.req("A1")
async def test_payee_must_be_another_user_wallet(client):
    a = await make_wallet(client, funds=1_000)
    system_id = query("SELECT id FROM accounts WHERE system_code = 'cash_out'")[0][0]

    to_self = await pay(client, a, a, 1)
    to_system = await client.post(
        "/transfers",
        json={"from_wallet_id": a.id, "to_wallet_id": system_id, "amount_paise": 1},
        headers=idem(a.auth),
    )

    assert to_self.json()["code"] == "SAME_WALLET"
    assert to_system.json()["code"] == "PAYEE_NOT_FOUND"


@pytest.mark.req("R7")
async def test_frozen_wallet_can_neither_pay_nor_receive(client):
    a, b = await make_wallet(client, funds=1_000), await make_wallet(client, funds=1_000)
    query("UPDATE accounts SET status = 'frozen' WHERE id = %s RETURNING id", a.id)

    for r in (await pay(client, a, b, 1), await pay(client, b, a, 1), await top_up(client, a, 1)):
        assert (r.status_code, r.json()["code"]) == (422, "WALLET_NOT_ACTIVE")


@pytest.mark.req("A1", "G5")
@pytest.mark.parametrize("amount", [0, -5, 10.5, "100", True, None, 10**13])
async def test_amount_must_be_a_positive_whole_number_of_paise(client, amount):
    a, b = await make_wallet(client, funds=1_000), await make_wallet(client)

    r = await pay(client, a, b, amount)

    assert (r.status_code, r.json()["code"]) == (400, "VALIDATION_ERROR")


@pytest.mark.req("A1")
async def test_duplicate_user_and_wallet_label(client):
    user = {"name": "Ravi", "email": f"ravi{await make_user(client)}@example.com"}
    user["phone"] = f"+9188{await make_user(client):010d}"
    first = await client.post("/users", json=user, headers=idem())
    again = await client.post("/users", json=user, headers=idem())
    wallet = await make_wallet(client)
    label = await client.post(
        f"/users/{wallet.user_id}/wallets", json={"label": "main"}, headers=idem(wallet.auth)
    )

    assert first.status_code == 201
    assert again.json()["code"] == "USER_ALREADY_EXISTS"
    assert label.json()["code"] == "WALLET_LABEL_TAKEN"


# --- reversal -----------------------------------------------------------------


@pytest.mark.req("R6b", "R13")
async def test_reversal_adds_a_compensating_transfer(client):
    a, b = await make_wallet(client, funds=1_000), await make_wallet(client)
    original = (await pay(client, a, b, 600)).json()

    r = await reverse(client, original["id"], reason="sent to the wrong person")

    assert r.status_code == 201
    body = r.json()
    assert (body["type"], body["reverses_transfer_id"]) == ("reversal", original["id"])
    assert (body["from_wallet_id"], body["to_wallet_id"]) == (b.id, a.id)
    assert (await balance(client, a), await balance(client, b)) == (1_000, 0)
    after = (await client.get(f"/transfers/{original['id']}", headers=a.auth)).json()
    assert after == {**original, "status": "reversed"}
    entries = query(
        "SELECT count(*) FROM ledger_entries WHERE transfer_id IN (%s, %s)",
        original["id"],
        body["id"],
    )
    assert entries == [(4,)]
    assert history(original["id"])[-1] == (
        "posted",
        "reversed",
        "admin",
        "sent to the wrong person",
    )
    assert_books(a, b)


@pytest.mark.req("R6b")
async def test_concurrent_reversals_undo_once(client):
    a, b = await make_wallet(client, funds=1_000), await make_wallet(client, funds=5_000)
    transfer_id = (await pay(client, a, b, 1_000)).json()["id"]

    responses = await asyncio.gather(*(reverse(client, transfer_id) for _ in range(10)))

    assert Counter(r.status_code for r in responses) == {201: 1, 409: 9}
    assert (await balance(client, a), await balance(client, b)) == (1_000, 5_000)


@pytest.mark.req("R6b")
async def test_reversal_cannot_overdraw_the_payee(client):
    a, b = await make_wallet(client, funds=1_000), await make_wallet(client)
    c = await make_wallet(client)
    transfer_id = (await pay(client, a, b, 1_000)).json()["id"]
    await pay(client, b, c, 1_000)

    r = await reverse(client, transfer_id)

    assert (r.status_code, r.json()["code"]) == (422, "INSUFFICIENT_FUNDS")
    assert stored_balance(b.id) == 0
    status = query("SELECT status::text FROM transfers WHERE id = %s", transfer_id)
    assert status == [("posted",)]


@pytest.mark.req("R6b")
async def test_a_reversal_cannot_be_reversed(client):
    a = await make_wallet(client, funds=1_000)
    transfer_id = query(
        "SELECT id FROM transfers WHERE to_account_id = %s AND type = 'topup'", a.id
    )[0][0]
    reversal_id = (await reverse(client, transfer_id)).json()["id"]

    r = await reverse(client, reversal_id)

    assert r.json()["code"] == "NOT_REVERSIBLE"
    assert (await reverse(client, 10**15)).json()["code"] == "TRANSFER_NOT_FOUND"


@pytest.mark.req("R6b")
async def test_reversal_needs_the_admin_token(client):
    r = await client.post("/admin/transfers/1/reverse", headers={"X-Admin-Token": "wrong"})
    assert r.status_code == 401


@pytest.mark.req("A1")
async def test_lab_endpoint_is_off_by_default(client):
    r = await client.post("/lab/naive-transfer", json={})
    assert r.status_code == 404
