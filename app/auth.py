"""Stub authentication (assumption): an upstream gateway has already authenticated the
caller and passes the user id in X-User-Id. Admin routes need X-Admin-Token."""

import secrets
from typing import Annotated

from fastapi import Header

from app.config import get_settings
from app.errors import DomainError

MAX_ID = 2**63 - 1


async def current_user(x_user_id: Annotated[str | None, Header()] = None) -> int:
    value = x_user_id or ""
    if not (value.isascii() and value.isdigit() and 0 < int(value) <= MAX_ID):
        raise DomainError("UNAUTHORIZED", "X-User-Id header with a user id is required", 401)
    return int(value)


async def require_admin(x_admin_token: Annotated[str | None, Header()] = None) -> str:
    expected = get_settings().admin_token.encode()
    if not secrets.compare_digest((x_admin_token or "").encode(), expected):
        raise DomainError("UNAUTHORIZED", "a valid X-Admin-Token header is required", 401)
    return "admin"
