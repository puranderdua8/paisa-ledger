from fastapi import APIRouter, Depends

from app.api.schemas import PathId, ReconRunOut, ReverseRequest, TransferOut
from app.auth import require_admin
from app.db import get_pool
from app.errors import DomainError
from app.idempotency import IdempotentRequest, require_idempotency_key, run_once
from app.ledger import transfer_service
from app.recon import runner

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


@router.post("/reconciliation/run", status_code=201, response_model=ReconRunOut)
async def run_reconciliation(
    actor: str = Depends(require_admin),
    idem: IdempotentRequest = Depends(require_idempotency_key),
):
    """Reconcile now. The job commits in its own REPEATABLE READ transaction, apart from
    the key's: it moves no money, so running it again after a lost response is harmless."""

    async def operation(conn):
        try:
            run_id = await runner.reconcile(actor)
        except runner.AlreadyRunning as exc:
            raise DomainError(
                "RECON_ALREADY_RUNNING",
                "a reconciliation is already running, retry shortly",
                409,
                headers={"Retry-After": "5"},
                retryable=True,
            ) from exc
        return ReconRunOut(**await runner.load_run(conn, run_id)), None

    return await run_once(idem, caller="admin", body=None, operation=operation)


@router.get(
    "/reconciliation/runs/{run_id}",
    response_model=ReconRunOut,
    dependencies=[Depends(require_admin)],
)
async def get_reconciliation_run(run_id: PathId):
    async with get_pool().connection() as conn:
        run = await runner.load_run(conn, run_id)
    if run is None:
        raise DomainError("RECON_RUN_NOT_FOUND", "reconciliation run not found", 404)
    return run
