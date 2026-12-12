import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import __version__
from app.api import admin, lab, transfers, users, wallets
from app.config import get_settings
from app.db import close_pool, get_pool, open_pool
from app.errors import DomainError, install_error_handling


@asynccontextmanager
async def lifespan(_: FastAPI):
    logging.basicConfig(level=get_settings().log_level)
    await open_pool()
    try:
        yield
    finally:
        await close_pool()


def create_app() -> FastAPI:
    app = FastAPI(title="paisa-ledger", version=__version__, lifespan=lifespan)
    install_error_handling(app)
    for router in (users.router, wallets.router, transfers.router, admin.router):
        app.include_router(router)
    if get_settings().lab_mode:
        app.include_router(lab.router)

    @app.get("/healthz")
    async def healthz():
        try:
            async with get_pool().connection() as conn:
                await conn.execute("SELECT 1")
        except Exception as exc:
            raise DomainError("DB_UNAVAILABLE", "database is unreachable", 503) from exc
        return {"status": "ok", "version": __version__}

    return app


app = create_app()
