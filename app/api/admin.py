from fastapi import APIRouter, Depends

from app.api.schemas import PathId, ReverseRequest, TransferOut
from app.auth import require_admin
from app.idempotency import IdempotentRequest, require_idempotency_key, run_once
from app.ledger import transfer_service

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/transfers/{transfer_id}/reverse", status_code=201, response_model=TransferOut)
async def reverse_transfer(
    transfer_id: PathId,
    body: ReverseRequest | None = None,
    actor: str = Depends(require_admin),
    idem: IdempotentRequest = Depends(require_idempotency_key),
):
    request = body or ReverseRequest()  # no body and {} are the same request

    async def operation(conn):
        reversal = await transfer_service.reverse(
            conn, transfer_id=transfer_id, actor=actor, reason=request.reason
        )
        return TransferOut.from_row(reversal), reversal["id"]

    return await run_once(idem, caller="admin", body=request, operation=operation)
