"""Lab-only endpoints. Mounted only when LAB_MODE=1; see app/ledger/naive_transfer.py."""

from fastapi import APIRouter, Depends

from app.api.schemas import TransferCreate
from app.auth import current_user
from app.db import get_pool
from app.errors import DomainError
from app.ledger.naive_transfer import naive_transfer

router = APIRouter(prefix="/lab", tags=["lab (unsafe)"])


@router.post("/naive-transfer", status_code=201)
async def naive(body: TransferCreate, caller: int = Depends(current_user)):
    async with get_pool().connection() as conn:
        cur = await conn.execute(
            "SELECT 1 FROM accounts WHERE id = %s AND user_id = %s",
            (body.from_wallet_id, caller),
        )
        if await cur.fetchone() is None:
            raise DomainError("WALLET_NOT_FOUND", "wallet not found", 404)
        transfer_id = await naive_transfer(
            conn,
            from_wallet_id=body.from_wallet_id,
            to_wallet_id=body.to_wallet_id,
            amount=body.amount_paise,
            actor=f"lab:user:{caller}",
        )
    return {"transfer_id": transfer_id}
