"""Create real users and funded wallets through the API.

Concurrency tests have to commit, and the ledger cannot be cleaned up afterwards, so
every test works on its own freshly created users.
"""

import uuid
from dataclasses import dataclass

import httpx

ADMIN = {"X-Admin-Token": "dev-admin-token"}


def idem(headers: dict | None = None) -> dict:
    """The headers plus a fresh Idempotency-Key: a new request, not a retry."""
    return {**(headers or {}), "Idempotency-Key": str(uuid.uuid4())}


@dataclass
class Wallet:
    user_id: int
    id: int

    @property
    def auth(self) -> dict:
        return {"X-User-Id": str(self.user_id)}


async def make_user(client: httpx.AsyncClient, name: str = "Asha") -> int:
    tag = uuid.uuid4()
    r = await client.post(
        "/users",
        json={
            "name": name,
            "email": f"{tag.hex}@example.com",
            "phone": f"+91{tag.int % 10**12:012d}",
        },
        headers=idem(),
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def make_wallet(client: httpx.AsyncClient, funds: int = 0, label: str = "main") -> Wallet:
    user_id = await make_user(client)
    r = await client.post(
        f"/users/{user_id}/wallets",
        json={"label": label},
        headers=idem({"X-User-Id": str(user_id)}),
    )
    assert r.status_code == 201, r.text
    wallet = Wallet(user_id=user_id, id=r.json()["id"])
    if funds:
        r = await top_up(client, wallet, funds)
        assert r.status_code == 201, r.text
    return wallet


async def top_up(client, wallet: Wallet, amount: int):
    return await client.post(
        f"/wallets/{wallet.id}/topup", json={"amount_paise": amount}, headers=idem(wallet.auth)
    )


async def pay(client, source: Wallet, destination: Wallet, amount: int, **extra):
    return await client.post(
        "/transfers",
        json={
            "from_wallet_id": source.id,
            "to_wallet_id": destination.id,
            "amount_paise": amount,
            **extra,
        },
        headers=idem(source.auth),
    )


async def balance(client, wallet: Wallet) -> int:
    r = await client.get(f"/wallets/{wallet.id}/balance", headers=wallet.auth)
    assert r.status_code == 200, r.text
    return r.json()["balance_paise"]
