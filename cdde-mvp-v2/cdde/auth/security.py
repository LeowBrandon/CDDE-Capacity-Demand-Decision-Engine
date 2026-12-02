"""Stateless HMAC-SHA256 JWT tokens, PBKDF2 verification, and RBAC helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sqlite3
import time
from typing import Callable

from fastapi import Depends, Header, HTTPException

from cdde import config

ROLE_LABELS = {
    "plant_scheduler": "Plant Scheduler",
    "plant_supervisor": "Plant Supervisor / Manager",
    "commercial_rep": "Project / Commercial Rep",
    "review_committee": "Cross-Functional Allocation Review",
}

ROLE_PERMISSIONS = {
    "plant_scheduler": {"demand:write", "capacity:write", "import:write", "ai:review", "read"},
    "plant_supervisor": {
        "demand:write", "capacity:write", "allocation:run", "allocation:decide",
        "scenario:run", "rules:write", "import:write", "ai:review", "read",
    },
    "commercial_rep": {"demand:write", "project:validate", "scenario:run", "read"},
    "review_committee": {
        "allocation:review", "allocation:run", "scenario:run", "rules:write", "kpi:write", "read",
    },
}


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + pad)


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, iters_s, salt, digest_hex = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), int(iters_s))
        return hmac.compare_digest(dk.hex(), digest_hex)
    except Exception:
        return False


def create_access_token(username: str, display_name: str, role: str) -> str:
    header = _b64url_encode(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    now = int(time.time())
    payload = _b64url_encode(
        json.dumps(
            {
                "sub": username,
                "name": display_name,
                "role": role,
                "iat": now,
                "exp": now + config.JWT_TTL_SECONDS,
            },
            separators=(",", ":"),
        ).encode()
    )
    signing_input = f"{header}.{payload}".encode("ascii")
    sig = hmac.new(config.JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64url_encode(sig)}"


def decode_access_token(token: str) -> dict:
    parts = token.split(".")
    if len(parts) != 3:
        raise HTTPException(401, "Malformed authentication token")
    header_b64, payload_b64, sig_b64 = parts
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected = hmac.new(config.JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(_b64url_encode(expected), sig_b64):
        raise HTTPException(401, "Invalid token signature")
    payload = json.loads(_b64url_decode(payload_b64))
    if int(payload.get("exp", 0)) < int(time.time()):
        raise HTTPException(401, "Authentication token expired")
    return payload


def get_current_user(
    authorization: str | None = Header(default=None),
    x_cdde_role: str | None = Header(default=None),
) -> dict:
    """Resolve current user from Bearer JWT, optional demo header, or default demo supervisor."""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
        claims = decode_access_token(token)
        role = claims.get("role", "plant_supervisor")
        return {
            "username": claims.get("sub", "user"),
            "display_name": claims.get("name", claims.get("sub", "User")),
            "role": role,
            "role_label": ROLE_LABELS.get(role, role),
            "permissions": sorted(ROLE_PERMISSIONS.get(role, {"read"})),
            "authenticated": True,
        }
    if x_cdde_role and x_cdde_role in ROLE_LABELS:
        return {
            "username": f"demo-{x_cdde_role}",
            "display_name": ROLE_LABELS[x_cdde_role],
            "role": x_cdde_role,
            "role_label": ROLE_LABELS[x_cdde_role],
            "permissions": sorted(ROLE_PERMISSIONS[x_cdde_role]),
            "authenticated": False,
        }
    # Default zero-friction demo context (full local supervisor + committee preview)
    return {
        "username": "demo-supervisor",
        "display_name": "Plant Supervisor (Demo)",
        "role": "plant_supervisor",
        "role_label": ROLE_LABELS["plant_supervisor"],
        "permissions": sorted(ROLE_PERMISSIONS["plant_supervisor"] | {"allocation:review", "kpi:write"}),
        "authenticated": False,
    }


def require_permission(perm: str) -> Callable:
    def _checker(user: dict = Depends(get_current_user)) -> dict:
        if perm not in user["permissions"]:
            raise HTTPException(
                403,
                f"Role '{user['role_label']}' lacks permission '{perm}'. "
                "Switch governance role or sign in with an authorised account.",
            )
        return user

    return _checker


def authenticate_user(conn: sqlite3.Connection, username: str, password: str) -> dict:
    row = conn.execute(
        "SELECT username, display_name, role, password_hash, active FROM users WHERE username=?",
        (username,),
    ).fetchone()
    if row is None or not row["active"] or not verify_password(password, row["password_hash"]):
        raise HTTPException(401, "Invalid username or password")
    token = create_access_token(row["username"], row["display_name"], row["role"])
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "username": row["username"],
            "display_name": row["display_name"],
            "role": row["role"],
            "role_label": ROLE_LABELS.get(row["role"], row["role"]),
            "permissions": sorted(ROLE_PERMISSIONS.get(row["role"], {"read"})),
        },
    }
