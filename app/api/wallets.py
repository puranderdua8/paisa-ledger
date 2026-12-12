"""Wallet reads and the two single-wallet money movements."""

from fastapi import APIRouter, Depends, Query

from app.api.schemas import (
    AmountRequest,
    BalanceOut,
    PathId,
    StatementOut,
    TransferOut,
    WithdrawalOut,
)
from app.auth import MAX_ID, current_user
from app.config import get_settings
from app.db import get_pool
from app.errors import DomainError
from app.idempotency import IdempotentRequest, require_idempotency_key, run_once
from app.ledger import transfer_service

router = APIRouter(prefix="/wallets", tags=["wallets"])


async def _own_wallet(conn, wallet_id: int, user_id: int) -> dict:
    cur = await conn.execute(
        "SELECT id, currency, balance FROM accounts "
        " WHERE id = %s AND user_id = %s AND kind = 'user_wallet'",
        (wallet_id, user_id),
    )
    wallet = await cur.fetchone()
    if wallet is None:
        raise DomainError("WALLET_NOT_FOUND", "wallet not found", 404)
    return wallet


@router.post("/{wallet_id}/topup", status_code=201, response_model=TransferOut)
async def top_up(
    wallet_id: PathId,
    body: AmountRequest,
    caller: int = Depends(current_user),
    idem: IdempotentRequest = Depends(require_idempotency_key),
):
    async def operation(conn):
        transfer = await transfer_service.top_up(
            conn, user_id=caller, wallet_id=wallet_id, amount=body.amount_paise, note=body.note
        )
        return TransferOut.from_row(transfer), transfer["id"]

    return await run_once(idem, caller=caller, body=body, operation=operation)


@router.post("/{wallet_id}/withdraw", status_code=201, response_model=WithdrawalOut)
async def withdraw(
    wallet_id: PathId,
    body: AmountRequest,
    caller: int = Depends(current_user),
    idem: IdempotentRequest = Depends(require_idempotency_key),
):
    async def operation(conn):
        withdrawal, fee = await transfer_service.withdraw(
            conn,
            user_id=caller,
            wallet_id=wallet_id,
            amount=body.amount_paise,
            fee=get_settings().withdrawal_fee_paise,
            note=body.note,
        )
        result = WithdrawalOut(
            **TransferOut.from_row(withdrawal).model_dump(),
            fee=TransferOut.from_row(fee) if fee else None,
        )
        return result, withdrawal["id"]

    return await run_once(idem, caller=caller, body=body, operation=operation)


@router.get("/{wallet_id}/balance", response_model=BalanceOut)
async def balance(wallet_id: PathId, caller: int = Depends(current_user)):
    async with get_pool().connection() as conn:
        wallet = await _own_wallet(conn, wallet_id, caller)
    return BalanceOut(
        wallet_id=wallet_id, currency=wallet["currency"], balance_paise=wallet["balance"]
    )


@router.get("/{wallet_id}/statement", response_model=StatementOut)
async def statement(
    wallet_id: PathId,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=MAX_ID),
    caller: int = Depends(current_user),
):
    """Newest first. Served by ledger_entries(account_id, created_at DESC, id DESC)."""
    async with get_pool().connection() as conn:
        await _own_wallet(conn, wallet_id, caller)
        cur = await conn.execute(
            "SELECT e.id AS entry_id, e.transfer_id, t.type, t.status, e.direction, "
            "       e.amount AS amount_paise, "
            "       CASE WHEN e.direction = 'debit' THEN t.to_account_id "
            "            ELSE t.from_account_id END AS counterparty_wallet_id, "
            "       t.note, e.created_at "
            "  FROM ledger_entries e JOIN transfers t ON t.id = e.transfer_id "
            " WHERE e.account_id = %s "
            " ORDER BY e.created_at DESC, e.id DESC "
            " LIMIT %s OFFSET %s",
            # one extra row tells us whether there is a next page
            (wallet_id, limit + 1, offset),
        )
        rows = await cur.fetchall()
    return StatementOut(
        wallet_id=wallet_id,
        limit=limit,
        offset=offset,
        entries=rows[:limit],
        next_offset=offset + limit if len(rows) > limit else None,
    )
