from fastapi import APIRouter, Depends
from psycopg import errors

from app.api.schemas import PathId, UserCreate, UserOut, WalletCreate, WalletOut
from app.auth import current_user
from app.errors import DomainError
from app.idempotency import IdempotentRequest, require_idempotency_key, run_once

router = APIRouter(prefix="/users", tags=["users"])


@router.post("", status_code=201, response_model=UserOut)
async def create_user(
    body: UserCreate,
    idem: IdempotentRequest = Depends(require_idempotency_key),
):
    async def operation(conn):
        try:
            cur = await conn.execute(
                "INSERT INTO users (name, email, phone) VALUES (%s, %s, %s) "
                "RETURNING id, name, email, phone, kyc_status",
                (body.name, body.email, body.phone),
            )
        except errors.UniqueViolation as exc:
            raise DomainError(
                "USER_ALREADY_EXISTS", "email or phone is already registered", 409
            ) from exc
        return UserOut(**await cur.fetchone()), None

    # Nobody is signed in yet, so these keys share one "public" scope.
    return await run_once(idem, caller="public", body=body, operation=operation)


@router.post("/{user_id}/wallets", status_code=201, response_model=WalletOut)
async def create_wallet(
    user_id: PathId,
    body: WalletCreate,
    caller: int = Depends(current_user),
    idem: IdempotentRequest = Depends(require_idempotency_key),
):
    async def operation(conn):
        if caller != user_id:
            raise DomainError("USER_NOT_FOUND", "user not found", 404)
        try:
            cur = await conn.execute(
                "INSERT INTO accounts (user_id, kind, label) VALUES (%s, 'user_wallet', %s) "
                "RETURNING id, label, currency, balance AS balance_paise, status",
                (user_id, body.label),
            )
        except errors.UniqueViolation as exc:
            raise DomainError("WALLET_LABEL_TAKEN", "you already have that wallet", 409) from exc
        return WalletOut(**await cur.fetchone()), None

    return await run_once(idem, caller=caller, body=body, operation=operation)
