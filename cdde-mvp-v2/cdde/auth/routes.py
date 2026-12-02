"""Authentication & demo governance role switching routes."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from cdde.auth.security import (
    ROLE_LABELS,
    ROLE_PERMISSIONS,
    authenticate_user,
    create_access_token,
    get_current_user,
)
from cdde.db import db_dep
from cdde.schemas import LoginIn, RoleSwitchIn

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login")
def login(body: LoginIn, conn: sqlite3.Connection = Depends(db_dep)):
    return authenticate_user(conn, body.username, body.password)


@router.post("/demo-role")
def switch_demo_role(body: RoleSwitchIn, conn: sqlite3.Connection = Depends(db_dep)):
    """Issue a signed JWT for any of the 4 proposal governance roles for rapid evaluation."""
    row = conn.execute(
        "SELECT username, display_name, role FROM users WHERE role=? LIMIT 1",
        (body.role,),
    ).fetchone()
    username = row["username"] if row else f"demo-{body.role}"
    display = row["display_name"] if row else ROLE_LABELS[body.role]
    token = create_access_token(username, display, body.role)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "username": username,
            "display_name": display,
            "role": body.role,
            "role_label": ROLE_LABELS[body.role],
            "permissions": sorted(ROLE_PERMISSIONS[body.role]),
        },
    }


@router.get("/me")
def me(user: dict = Depends(get_current_user)):
    return user


@router.get("/roles")
def list_roles():
    return [
        {
            "role": role,
            "label": label,
            "permissions": sorted(ROLE_PERMISSIONS[role]),
        }
        for role, label in ROLE_LABELS.items()
    ]
