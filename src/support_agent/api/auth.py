"""Demo login: HMAC-signed bearer tokens. Not production auth (non-goal, see README)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Annotated, Literal

from fastapi import Depends, Header, HTTPException, Request, status
from pydantic import BaseModel


class Principal(BaseModel):
    role: Literal["customer", "agent"]
    customer_id: int | None = None
    name: str
    agent_id: str | None = None  # random id issued at agent login; claims and replies use it


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def issue_token(principal: Principal, secret: str) -> str:
    payload = _b64(principal.model_dump_json().encode())
    sig = _b64(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
    return f"{payload}.{sig}"


def read_token(token: str, secret: str) -> Principal | None:
    try:
        payload, sig = token.split(".", 1)
    except ValueError:
        return None
    expected = _b64(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        return Principal.model_validate(json.loads(_unb64(payload)))
    except ValueError:
        return None


def optional_principal(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> Principal | None:
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    secret = request.app.state.container.settings.demo_auth_secret.get_secret_value()
    principal = read_token(authorization.split(" ", 1)[1], secret)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token")
    return principal


def require_agent(
    principal: Annotated[Principal | None, Depends(optional_principal)],
) -> Principal:
    if principal is None or principal.role != "agent":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "human agent login required")
    return principal
