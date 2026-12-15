from __future__ import annotations

import asyncio
import hashlib
import time

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm

from src.api.auth import ACCESS_TOKEN_EXPIRE_MINUTES, authenticate_user, create_access_token
from src.api.schemas import TokenResponse

router = APIRouter(prefix="/auth", tags=["Authentication"])
_attempts: dict[str, list[float]] = {}
_attempts_lock = asyncio.Lock()
_WINDOW_SECONDS = 300
_MAX_ATTEMPTS = 5

@router.post("/token", response_model=TokenResponse, summary="Obtain a short-lived access token")
async def login_for_access_token(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
) -> TokenResponse:
    now = time.monotonic()
    client_host = request.client.host if request.client else "unknown"
    key = hashlib.sha256(f"{client_host}:{form_data.username.casefold()}".encode()).hexdigest()
    async with _attempts_lock:
        for old_key, timestamps in list(_attempts.items()):
            fresh = [stamp for stamp in timestamps if now - stamp < _WINDOW_SECONDS]
            if fresh:
                _attempts[old_key] = fresh
            else:
                _attempts.pop(old_key, None)
        recent = _attempts.get(key, [])
        if key not in _attempts and len(_attempts) >= 10000:
            raise HTTPException(status_code=429, detail="Too many login attempts")
        if len(recent) >= _MAX_ATTEMPTS:
            _attempts[key] = recent
            raise HTTPException(status_code=429, detail="Too many login attempts")
        recent.append(now)
        _attempts[key] = recent
    user = await authenticate_user(email=form_data.username, password=form_data.password)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = create_access_token({"sub": user.id, "email": user.email, "role": user.role})
    return TokenResponse(access_token=token, token_type="bearer")
