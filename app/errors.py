"""One error shape everywhere: {"code": "...", "message": "...", "request_id": "..."}."""

import logging
import uuid
from contextvars import ContextVar

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg import errors as pg_errors
from psycopg_pool import PoolTimeout
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger(__name__)

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")


class DomainError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 422,
        headers: dict[str, str] | None = None,
        retryable: bool = False,
    ):
        super().__init__(message)
        self.headers = headers
        # True for "not now" answers: they are never saved against an Idempotency-Key.
        self.retryable = retryable
        self.code = code
        self.message = message
        self.status_code = status_code


def error_body(code: str, message: str) -> dict:
    return {"code": code, "message": message, "request_id": request_id_var.get()}


_HTTP_CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    422: "UNPROCESSABLE",
}


def install_error_handling(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next):
        rid = request.headers.get("X-Request-Id") or str(uuid.uuid4())
        token = request_id_var.set(rid)
        try:
            response = await call_next(request)
        finally:
            request_id_var.reset(token)
        response.headers["X-Request-Id"] = rid
        return response

    @app.exception_handler(DomainError)
    async def domain_error_handler(_: Request, exc: DomainError):
        body = error_body(exc.code, exc.message)
        return JSONResponse(body, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_: Request, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", ()))
        msg = f"{where}: {first.get('msg', 'invalid request')}" if where else "invalid request"
        return JSONResponse(error_body("VALIDATION_ERROR", msg), status_code=400)

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(_: Request, exc: StarletteHTTPException):
        code = _HTTP_CODES.get(exc.status_code, "HTTP_ERROR")
        return JSONResponse(error_body(code, str(exc.detail)), status_code=exc.status_code)

    @app.exception_handler(pg_errors.LockNotAvailable)
    async def lock_timeout_handler(_: Request, __: pg_errors.LockNotAvailable):
        # lock_timeout fired: the transaction rolled back, so nothing moved.
        body = error_body("WALLET_BUSY", "the wallet is busy, retry shortly")
        return JSONResponse(body, status_code=409, headers={"Retry-After": "1"})

    @app.exception_handler(PoolTimeout)
    async def pool_timeout_handler(_: Request, __: PoolTimeout):
        body = error_body("OVERLOADED", "no database connection available, retry shortly")
        return JSONResponse(body, status_code=503, headers={"Retry-After": "1"})

    @app.exception_handler(Exception)
    async def unhandled_handler(_: Request, exc: Exception):
        log.exception("unhandled error", exc_info=exc)
        return JSONResponse(error_body("INTERNAL", "internal server error"), status_code=500)
