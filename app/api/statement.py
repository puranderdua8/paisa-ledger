"""Ask a question about your own statement in plain English."""

import logging
from datetime import datetime

from fastapi import APIRouter, Depends

from app import idempotency
from app.api.schemas import AskRequest, PathId
from app.auth import current_user
from app.errors import DomainError
from app.idempotency import IdempotentRequest, require_idempotency_key, run_once
from app.llm import LLMClient, LLMError, get_llm
from app.qa import parser, queries

log = logging.getLogger(__name__)

router = APIRouter(prefix="/users", tags=["statement"])


@router.post("/{user_id}/statement/ask", response_model=queries.Answer)
async def ask(
    user_id: PathId,
    body: AskRequest,
    caller: int = Depends(current_user),
    idem: IdempotentRequest = Depends(require_idempotency_key),
    llm: LLMClient = Depends(get_llm),
):
    if user_id != caller:
        raise DomainError("USER_NOT_FOUND", "user not found", 404)
    saved = await idempotency.saved_response(idem, caller=caller, body=body)
    if saved is not None:
        return saved

    # Before the transaction: a slow model must not hold a database connection. If it is
    # down, nothing is saved and the same key can be retried.
    today = datetime.now(queries.TZ).date()
    try:
        reply = await parser.ask_model(llm, body.question, today)
    except LLMError as exc:
        log.warning("statement question not answered: %s", exc)
        raise DomainError(
            "LLM_UNAVAILABLE",
            "statement questions are unavailable, retry shortly",
            503,
            headers={"Retry-After": "30"},
        ) from exc

    async def operation(conn):
        intent = parser.interpret(body.question, reply, today)
        return await queries.answer(conn, caller, intent), None

    return await run_once(idem, caller=caller, body=body, operation=operation, success_status=200)
