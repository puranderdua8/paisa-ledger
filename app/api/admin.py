from fastapi import APIRouter, Depends

from app.api.schemas import PathId, ReverseRequest, TransferOut
from app.auth import require_admin
from app.db import get_pool
from app.ledger import transfer_service

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/transfers/{transfer_id}/reverse", status_code=201, response_model=TransferOut)
async def reverse_transfer(
    transfer_id: PathId, body: ReverseRequest | None = None, actor: str = Depends(require_admin)
):
    async with get_pool().connection() as conn:
        reversal = await transfer_service.reverse(
            conn, transfer_id=transfer_id, actor=actor, reason=body.reason if body else None
        )
    return TransferOut.from_row(reversal)
