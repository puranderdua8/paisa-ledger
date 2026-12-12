from fastapi import APIRouter, Depends

from app.api.schemas import PathId, TransferCreate, TransferOut
from app.auth import current_user
from app.db import get_pool
from app.errors import DomainError
from app.idempotency import IdempotentRequest, require_idempotency_key, run_once
from app.ledger import transfer_service

router = APIRouter(prefix="/transfers", tags=["transfers"])


@router.post("", status_code=201, response_model=TransferOut)
async def create_transfer(
    body: TransferCreate,
    caller: int = Depends(current_user),
    idem: IdempotentRequest = Depends(require_idempotency_key),
):
    async def operation(conn):
        transfer = await transfer_service.pay(
            conn,
            user_id=caller,
            from_wallet_id=body.from_wallet_id,
            to_wallet_id=body.to_wallet_id,
            amount=body.amount_paise,
            note=body.note,
        )
        return TransferOut.from_row(transfer), transfer["id"]

    return await run_once(idem, caller=caller, body=body, operation=operation)


@router.get("/{transfer_id}", response_model=TransferOut)
async def get_transfer(transfer_id: PathId, caller: int = Depends(current_user)):
    """Visible to the owner of either side."""
    async with get_pool().connection() as conn:
        cur = await conn.execute(
            "SELECT t.id, t.type, t.status, t.amount, t.from_account_id, t.to_account_id, "
            "       t.note, t.parent_transfer_id, t.reverses_transfer_id, t.created_at, "
            "       t.posted_at "
            "  FROM transfers t "
            " WHERE t.id = %s AND EXISTS (SELECT 1 FROM accounts a "
            "       WHERE a.id IN (t.from_account_id, t.to_account_id) AND a.user_id = %s)",
            (transfer_id, caller),
        )
        transfer = await cur.fetchone()
    if transfer is None:
        raise DomainError("TRANSFER_NOT_FOUND", "transfer not found", 404)
    return TransferOut.from_row(transfer)
