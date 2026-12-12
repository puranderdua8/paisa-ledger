"""Balance and statement reads."""

import pytest

from tests.helpers import balance, make_wallet, pay

pytestmark = pytest.mark.req("R9")


async def statement(client, wallet, **params):
    r = await client.get(f"/wallets/{wallet.id}/statement", params=params, headers=wallet.auth)
    assert r.status_code == 200, r.text
    return r.json()


async def test_newest_first_with_direction_and_counterparty(client):
    a, b = await make_wallet(client, funds=10_000), await make_wallet(client)
    await pay(client, a, b, 100, note="first")
    await pay(client, a, b, 200, note="second")

    page = await statement(client, a)

    assert [(e["type"], e["direction"], e["amount_paise"]) for e in page["entries"]] == [
        ("p2p", "debit", 200),
        ("p2p", "debit", 100),
        ("topup", "credit", 10_000),
    ]
    assert page["entries"][0]["counterparty_wallet_id"] == b.id
    assert page["entries"][0]["note"] == "second"
    assert page["next_offset"] is None
    assert await balance(client, a) == 9_700


async def test_pages_do_not_overlap(client):
    a, b = await make_wallet(client, funds=10_000), await make_wallet(client)
    for amount in range(1, 7):
        await pay(client, a, b, amount)

    seen, offset = [], 0
    while offset is not None:
        page = await statement(client, a, limit=3, offset=offset)
        seen += [e["amount_paise"] for e in page["entries"]]
        offset = page["next_offset"]

    assert seen == [6, 5, 4, 3, 2, 1, 10_000]


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"offset": -1}])
async def test_page_bounds_are_validated(client, params):
    a = await make_wallet(client)
    r = await client.get(f"/wallets/{a.id}/statement", params=params, headers=a.auth)
    assert r.status_code == 400


@pytest.mark.req("A4")
async def test_cursor_pages_cover_every_entry_once_even_as_new_ones_arrive(client):
    a, b = await make_wallet(client, funds=10_000), await make_wallet(client)
    for amount in range(1, 7):
        await pay(client, a, b, amount)

    page = await statement(client, a, limit=3)
    seen = [e["amount_paise"] for e in page["entries"]]
    # A newer entry would push an OFFSET page along by one; a cursor is unaffected.
    await pay(client, a, b, 99)
    while page["next_cursor"]:
        page = await statement(client, a, limit=3, cursor=page["next_cursor"])
        assert page["next_offset"] is None
        seen += [e["amount_paise"] for e in page["entries"]]

    assert seen == [6, 5, 4, 3, 2, 1, 10_000]


@pytest.mark.req("A4")
@pytest.mark.parametrize(
    "params",
    [
        {"cursor": "not-a-cursor"},
        {"cursor": ""},
        {"cursor": "MjAyNi0wMS0wMXwx"},  # a date without a time zone
        {"cursor": "x", "offset": 3},
    ],
)
async def test_bad_cursors_are_rejected(client, params):
    a = await make_wallet(client)
    r = await client.get(f"/wallets/{a.id}/statement", params=params, headers=a.auth)
    assert r.status_code == 400
