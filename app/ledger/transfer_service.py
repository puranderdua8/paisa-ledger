"""THE money path. Every query, transaction boundary and row lock is written out here.

Isolation is READ COMMITTED plus SELECT ... FOR UPDATE:

1. BEGIN.
2. Lock every account the transfer touches, in ascending id order, so that two
   transfers can never wait on each other in a cycle.
3. Check the balance that the lock returned. It is the latest committed one: after
   waiting for a lock, READ COMMITTED re-reads the row.
4. Insert the transfer and its two ledger entries, and update both balances.
5. COMMIT. The deferred trigger proves the entries balance; the CHECK on
   accounts.balance is the backstop against an overdraft.

Each public function opens its transaction with conn.transaction(). If the caller
already has one open, psycopg makes it a SAVEPOINT instead. That is the case for API
requests: app/idempotency.py owns the outer transaction and its COMMIT.
"""

from dataclasses import dataclass

from psycopg import AsyncConnection

from app.errors import DomainError

LOCK_TIMEOUT = "5s"


@dataclass(frozen=True)
class Account:
    id: int
    kind: str
    user_id: int | None
    status: str
    balance: int


async def _set_context(conn: AsyncConnection, actor: str, reason: str = "") -> None:
    # set_config(..., true) is SET LOCAL with a bind parameter: it ends with the transaction.
    # The audit trigger refuses any status change that has no app.actor.
    await conn.execute(
        "SELECT set_config('app.actor', %s, true), set_config('app.reason', %s, true), "
        "       set_config('lock_timeout', %s, true)",
        (actor, reason, LOCK_TIMEOUT),
    )


async def _lock_accounts(conn: AsyncConnection, ids: list[int]) -> dict[int, Account]:
    cur = await conn.execute(
        "SELECT id, kind, user_id, status, balance FROM accounts "
        " WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
        (ids,),
    )
    return {row["id"]: Account(**row) for row in await cur.fetchall()}


async def _system_account_id(conn: AsyncConnection, code: str) -> int:
    cur = await conn.execute("SELECT id FROM accounts WHERE system_code = %s", (code,))
    return (await cur.fetchone())["id"]


def _require_own_wallet(account: Account | None, user_id: int) -> None:
    # "Not yours" and "does not exist" look the same, so wallet ids cannot be probed.
    if account is None or account.kind != "user_wallet" or account.user_id != user_id:
        raise DomainError("WALLET_NOT_FOUND", "wallet not found", 404)


def _require_active(account: Account) -> None:
    if account.status != "active":
        raise DomainError("WALLET_NOT_ACTIVE", f"wallet {account.id} is {account.status}")


def _require_funds(account: Account, amount: int) -> None:
    if account.kind == "user_wallet" and account.balance < amount:
        raise DomainError("INSUFFICIENT_FUNDS", "wallet balance is too low")


async def _post(
    conn: AsyncConnection,
    *,
    type_: str,
    amount: int,
    source_id: int,
    destination_id: int,
    initiated_by: str,
    note: str | None = None,
    parent_transfer_id: int | None = None,
    reverses_transfer_id: int | None = None,
) -> dict:
    """Write one posted transfer. Both accounts must already be locked by the caller."""
    cur = await conn.execute(
        "INSERT INTO transfers (type, status, amount, from_account_id, to_account_id, note, "
        "    initiated_by, parent_transfer_id, reverses_transfer_id, posted_at) "
        "VALUES (%s, 'posted', %s, %s, %s, %s, %s, %s, %s, now()) "
        "RETURNING id, type, status, amount, from_account_id, to_account_id, note, "
        "    parent_transfer_id, reverses_transfer_id, created_at, posted_at",
        (
            type_,
            amount,
            source_id,
            destination_id,
            note,
            initiated_by,
            parent_transfer_id,
            reverses_transfer_id,
        ),
    )
    transfer = await cur.fetchone()

    # clock_timestamp(), not now(): now() is when the transaction began, which may be before
    # it waited for the lock. Taken under the lock, entry times follow each account's history.
    await conn.execute(
        "INSERT INTO ledger_entries (transfer_id, account_id, direction, amount, created_at) "
        "VALUES (%(tid)s, %(src)s, 'debit',  %(amount)s, clock_timestamp()), "
        "       (%(tid)s, %(dst)s, 'credit', %(amount)s, clock_timestamp())",
        {"tid": transfer["id"], "src": source_id, "dst": destination_id, "amount": amount},
    )
    await conn.execute(
        "UPDATE accounts SET balance = balance - %s WHERE id = %s", (amount, source_id)
    )
    await conn.execute(
        "UPDATE accounts SET balance = balance + %s WHERE id = %s", (amount, destination_id)
    )
    return transfer


async def top_up(
    conn: AsyncConnection, *, user_id: int, wallet_id: int, amount: int, note: str | None = None
) -> dict:
    """Money enters from the outside world: cash_in -> wallet."""
    actor = f"user:{user_id}"
    async with conn.transaction():
        await _set_context(conn, actor)
        cash_in = await _system_account_id(conn, "cash_in")
        accounts = await _lock_accounts(conn, [cash_in, wallet_id])

        wallet = accounts.get(wallet_id)
        _require_own_wallet(wallet, user_id)
        _require_active(wallet)

        return await _post(
            conn,
            type_="topup",
            amount=amount,
            source_id=cash_in,
            destination_id=wallet_id,
            initiated_by=actor,
            note=note,
        )


async def pay(
    conn: AsyncConnection,
    *,
    user_id: int,
    from_wallet_id: int,
    to_wallet_id: int,
    amount: int,
    note: str | None = None,
) -> dict:
    """Wallet to wallet (p2p)."""
    if from_wallet_id == to_wallet_id:
        raise DomainError("SAME_WALLET", "source and destination wallets must differ")

    actor = f"user:{user_id}"
    async with conn.transaction():
        await _set_context(conn, actor)
        accounts = await _lock_accounts(conn, [from_wallet_id, to_wallet_id])

        source = accounts.get(from_wallet_id)
        _require_own_wallet(source, user_id)
        destination = accounts.get(to_wallet_id)
        if destination is None or destination.kind != "user_wallet":
            raise DomainError("PAYEE_NOT_FOUND", "destination wallet not found", 404)
        _require_active(source)
        _require_active(destination)
        _require_funds(source, amount)

        return await _post(
            conn,
            type_="p2p",
            amount=amount,
            source_id=from_wallet_id,
            destination_id=to_wallet_id,
            initiated_by=actor,
            note=note,
        )


async def withdraw(
    conn: AsyncConnection,
    *,
    user_id: int,
    wallet_id: int,
    amount: int,
    fee: int,
    note: str | None = None,
) -> tuple[dict, dict | None]:
    """Money leaves: wallet -> cash_out, plus a linked wallet -> fee_revenue transfer.

    Both are written in one transaction, so there is never a withdrawal without its fee.
    """
    actor = f"user:{user_id}"
    async with conn.transaction():
        await _set_context(conn, actor)
        cash_out = await _system_account_id(conn, "cash_out")
        fee_revenue = await _system_account_id(conn, "fee_revenue")
        ids = [wallet_id, cash_out] + ([fee_revenue] if fee else [])
        accounts = await _lock_accounts(conn, ids)

        wallet = accounts.get(wallet_id)
        _require_own_wallet(wallet, user_id)
        _require_active(wallet)
        _require_funds(wallet, amount + fee)

        withdrawal = await _post(
            conn,
            type_="withdrawal",
            amount=amount,
            source_id=wallet_id,
            destination_id=cash_out,
            initiated_by=actor,
            note=note,
        )
        fee_transfer = None
        if fee:
            fee_transfer = await _post(
                conn,
                type_="fee",
                amount=fee,
                source_id=wallet_id,
                destination_id=fee_revenue,
                initiated_by=actor,
                parent_transfer_id=withdrawal["id"],
            )
        return withdrawal, fee_transfer


async def reverse(
    conn: AsyncConnection, *, transfer_id: int, actor: str, reason: str | None = None
) -> dict:
    """Undo a posted transfer with a new transfer in the opposite direction.

    History is never edited: the original keeps its entries and is marked 'reversed'.
    Lock order is the original transfer row first, then the accounts by id. Only this
    function locks transfer rows, so it cannot deadlock against the payments above.
    """
    async with conn.transaction():
        await _set_context(conn, actor, reason or "")
        cur = await conn.execute(
            "SELECT id, type, status, amount, from_account_id, to_account_id "
            "  FROM transfers WHERE id = %s FOR UPDATE",
            (transfer_id,),
        )
        original = await cur.fetchone()
        if original is None:
            raise DomainError("TRANSFER_NOT_FOUND", "transfer not found", 404)
        if original["status"] == "reversed":
            raise DomainError("ALREADY_REVERSED", "transfer is already reversed", 409)
        if original["status"] != "posted" or original["type"] == "reversal":
            raise DomainError(
                "NOT_REVERSIBLE", "only a posted, non-reversal transfer can be undone"
            )

        source_id = original["to_account_id"]
        destination_id = original["from_account_id"]
        accounts = await _lock_accounts(conn, [source_id, destination_id])
        # A correction is allowed on a frozen wallet, but it still cannot overdraw one.
        _require_funds(accounts[source_id], original["amount"])

        reversal = await _post(
            conn,
            type_="reversal",
            amount=original["amount"],
            source_id=source_id,
            destination_id=destination_id,
            initiated_by=actor,
            note=reason,
            reverses_transfer_id=transfer_id,
        )
        await conn.execute("UPDATE transfers SET status = 'reversed' WHERE id = %s", (transfer_id,))
        return reversal
