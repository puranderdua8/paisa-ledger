"""DELIBERATELY BROKEN. Kept to show what the row locks in transfer_service.py prevent.

It reads the balance without a lock, decides in application code, then writes back an
absolute balance. Under READ COMMITTED, concurrent calls all see the same old balance,
so they all pass the check and overwrite each other's update (a lost update). The
ledger entries are still written, so the stored balance no longer matches the ledger.

Reachable only from scripts/break_it.py and, with LAB_MODE=1, POST /lab/naive-transfer.
Never point it at a database you care about.
"""

import asyncio

from psycopg import AsyncConnection

from app.errors import DomainError


async def naive_transfer(
    conn: AsyncConnection,
    *,
    from_wallet_id: int,
    to_wallet_id: int,
    amount: int,
    actor: str = "lab",
    think_seconds: float = 0.01,
) -> int:
    async with conn.transaction():
        await conn.execute("SELECT set_config('app.actor', %s, true)", (actor,))

        # BUG: no FOR UPDATE, so these values can be stale by the time they are used.
        cur = await conn.execute("SELECT balance FROM accounts WHERE id = %s", (from_wallet_id,))
        source_balance = (await cur.fetchone())["balance"]
        cur = await conn.execute("SELECT balance FROM accounts WHERE id = %s", (to_wallet_id,))
        destination_balance = (await cur.fetchone())["balance"]

        if source_balance < amount:
            raise DomainError("INSUFFICIENT_FUNDS", "wallet balance is too low")

        # Stands in for the work a real service does between the read and the write.
        await asyncio.sleep(think_seconds)

        cur = await conn.execute(
            "INSERT INTO transfers (type, status, amount, from_account_id, to_account_id, "
            "    initiated_by, posted_at) "
            "VALUES ('p2p', 'posted', %s, %s, %s, %s, now()) RETURNING id",
            (amount, from_wallet_id, to_wallet_id, actor),
        )
        transfer_id = (await cur.fetchone())["id"]
        await conn.execute(
            "INSERT INTO ledger_entries (transfer_id, account_id, direction, amount) "
            "VALUES (%s, %s, 'debit', %s), (%s, %s, 'credit', %s)",
            (transfer_id, from_wallet_id, amount, transfer_id, to_wallet_id, amount),
        )

        # BUG: writes a value computed from the stale read, erasing other transfers.
        await conn.execute(
            "UPDATE accounts SET balance = %s WHERE id = %s",
            (source_balance - amount, from_wallet_id),
        )
        await conn.execute(
            "UPDATE accounts SET balance = %s WHERE id = %s",
            (destination_balance + amount, to_wallet_id),
        )
        return transfer_id
