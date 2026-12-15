from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy import text

from src.memory.db import _get_engine

JWT_ALGORITHM = "HS256"
try:
    ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))
except ValueError as exc:
    raise RuntimeError("ACCESS_TOKEN_EXPIRE_MINUTES must be an integer") from exc
if not 1 <= ACCESS_TOKEN_EXPIRE_MINUTES <= 60:
    raise RuntimeError("ACCESS_TOKEN_EXPIRE_MINUTES must be between 1 and 60")

def jwt_secret() -> str:
    value = os.getenv("JWT_SECRET_KEY", "")
    if len(value.encode("utf-8")) < 32 or value.strip().lower() in {"changeme", "secret", "replace-me"}:
        raise RuntimeError("JWT_SECRET_KEY must be explicitly configured with at least 32 bytes")
    return value

Role = Literal["admin", "sales_rep", "viewer"]
_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto", bcrypt__rounds=12)
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/token")

@dataclass(frozen=True)
class User:
    id: str
    email: str
    role: str

def _password_byte_length(plain: str) -> int:
    return len(plain.encode("utf-8"))

def hash_password(plain: str) -> str:
    length = _password_byte_length(plain)
    if not 16 <= length <= 72:
        raise ValueError("Password must be between 16 and 72 UTF-8 bytes")
    return _pwd_context.hash(plain)

def verify_password(plain: str, hashed: str) -> bool:
    if not 16 <= _password_byte_length(plain) <= 72:
        return False
    try:
        return _pwd_context.verify(plain, hashed)
    except (ValueError, TypeError):
        return False

_CREATE_USERS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email VARCHAR(320) NOT NULL UNIQUE,
    hashed_password VARCHAR(255) NOT NULL,
    role VARCHAR(20) NOT NULL DEFAULT 'viewer'
        CHECK (role IN ('admin', 'sales_rep', 'viewer')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_users_email ON users (email);
"""

async def init_users_db() -> None:
    if os.getenv("ALLOW_SCHEMA_INIT", "").lower() != "true":
        raise RuntimeError("Schema creation is disabled; use a reviewed migration")
    engine = _get_engine()
    async with engine.begin() as conn:
        for stmt in _CREATE_USERS_TABLE_SQL.split(";"):
            if stmt.strip():
                await conn.execute(text(stmt))

async def seed_admin() -> None:
    if os.getenv("SEED_ADMIN_ON_STARTUP", "").lower() != "true":
        raise RuntimeError("Administrator seeding is disabled")
    email = os.getenv("ADMIN_EMAIL", "").strip()
    password = os.getenv("ADMIN_PASSWORD", "")
    if not email:
        raise RuntimeError("Explicit ADMIN_EMAIL and ADMIN_PASSWORD are required")
    try:
        hashed = hash_password(password)
    except ValueError as exc:
        raise RuntimeError("ADMIN_PASSWORD must be between 16 and 72 UTF-8 bytes") from exc
    engine = _get_engine()
    async with engine.begin() as conn:
        result = await conn.execute(text("SELECT COUNT(*) FROM users"))
        if int(result.scalar() or 0) != 0:
            raise RuntimeError("Refusing to seed an administrator into a non-empty users table")
        await conn.execute(
            text("INSERT INTO users (email, hashed_password, role) VALUES (:email, :hashed, 'admin')"),
            {"email": email, "hashed": hashed},
        )

async def get_user_by_email(email: str) -> dict | None:
    engine = _get_engine()
    async with engine.connect() as conn:
        result = await conn.execute(
            text("SELECT id::text, email, hashed_password, role FROM users WHERE email = :email LIMIT 1"),
            {"email": email},
        )
        row = result.fetchone()
    if row is None:
        return None
    return {"id": str(row.id), "email": row.email, "hashed_password": row.hashed_password, "role": row.role}

async def authenticate_user(email: str, password: str) -> User | None:
    row = await get_user_by_email(email)
    if row is None or not verify_password(password, row["hashed_password"]):
        return None
    return User(id=row["id"], email=row["email"], role=row["role"])

def create_access_token(data: dict, expires_delta: timedelta | None = None) -> str:
    payload = data.copy()
    payload["exp"] = datetime.now(tz=timezone.utc) + (
        expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    return jwt.encode(payload, jwt_secret(), algorithm=JWT_ALGORITHM)

_credentials_exception = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Could not validate credentials.",
    headers={"WWW-Authenticate": "Bearer"},
)

async def get_current_user(token: str = Depends(oauth2_scheme)) -> User:
    return await get_current_user_from_token(token)

async def get_current_user_from_token(token: str) -> User:
    try:
        payload = jwt.decode(token, jwt_secret(), algorithms=[JWT_ALGORITHM])
        user_id = payload.get("sub")
        email = payload.get("email")
        role = payload.get("role")
        if not user_id or not email or role not in {"admin", "sales_rep", "viewer"}:
            raise _credentials_exception
    except (JWTError, RuntimeError):
        raise _credentials_exception
    row = await get_user_by_email(str(email))
    if row is None or row["id"] != str(user_id) or row["role"] != role:
        raise _credentials_exception
    return User(id=row["id"], email=row["email"], role=row["role"])

def require_roles(*allowed: str):
    async def _guard(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient role")
        return user
    _guard.__name__ = "require_" + "_or_".join(allowed)
    return Depends(_guard)
