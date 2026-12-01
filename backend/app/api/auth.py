import asyncio
import secrets
from collections import OrderedDict, deque
from time import monotonic
from typing import Annotated

import jwt
from argon2.exceptions import VerificationError
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.common import DB, APIError
from app.db.models import AuthUser
from app.db.security import COOKIE, PASSWORDS, SESSION_SECONDS, bearer, digest, issue, read
from app.db.session import now, write_transaction

router = APIRouter(prefix="/api/v1/auth")


class Login(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=512)


class PasswordChange(BaseModel):
    current_password: str = Field(max_length=512)
    new_password: str = Field(min_length=12, max_length=512)


class Logout(BaseModel):
    all_devices: bool = False


class LoginLimiter:
    def __init__(self):
        self.failures: OrderedDict[str, deque] = OrderedDict()
        self.lock = asyncio.Lock()

    def check(self, ip):
        current = monotonic()
        attempts = self.failures.setdefault(ip, deque())
        self.failures.move_to_end(ip)
        if len(self.failures) > 2048:
            self.failures.popitem(last=False)
        while attempts and current - attempts[0] >= 900:
            attempts.popleft()
        if len(attempts) >= 5:
            raise APIError(429, "AUTH_RATE_LIMITED", "尝试次数过多，请在 15 分钟后重试")
        return attempts


def identity(user, settings):
    return {
        "username": user.username,
        "timezone": settings.noticer_timezone,
        "onboarding_completed": user.token_version > 1,
    }


def cookie(response, settings, user):
    response.set_cookie(
        COOKIE,
        issue(settings, user),
        max_age=SESSION_SECONDS,
        httponly=True,
        secure=settings.noticer_secure_cookie,
        samesite="lax",
    )


async def current_user(request: Request, db: DB):
    settings = request.app.state.settings
    provided = bearer(request)
    token = provided or request.cookies.get(COOKIE, "")
    if not provided and request.method not in {"GET", "HEAD", "OPTIONS"}:
        if request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}:
            raise APIError(403, "AUTH_ORIGIN_FORBIDDEN", "请求来源无效")
    try:
        claims = read(settings, token)
    except jwt.InvalidTokenError:
        raise APIError(401, "AUTH_INVALID_CREDENTIALS", "请登录") from None
    user = await db.get(AuthUser, claims["sub"])
    if user is None or claims["ver"] != user.token_version:
        raise APIError(401, "AUTH_TOKEN_REVOKED", "会话已失效，请重新登录")
    return user


WebUser = Annotated[AuthUser, Depends(current_user)]
web_only = [Depends(current_user)]


@router.post("/login")
async def login(body: Login, request: Request, response: Response, db: DB):
    settings = request.app.state.settings
    forwarded = request.headers.get("X-Real-IP") if settings.noticer_trust_proxy else None
    ip = forwarded or (request.client.host if request.client else "unknown")
    limiter = request.app.state.limiter
    async with limiter.lock:
        attempts = limiter.check(ip)
        user = await db.scalar(select(AuthUser))
        try:
            valid = await asyncio.to_thread(PASSWORDS.verify, user.password_hash, body.password)
        except VerificationError:
            valid = False
        if not valid or user.username != body.username:
            attempts.append(monotonic())
            raise APIError(401, "AUTH_INVALID_CREDENTIALS", "用户名或密码错误")
        limiter.failures.pop(ip, None)
        user.last_login_at = now()
        await db.commit()
    cookie(response, settings, user)
    return identity(user, settings)


@router.get("/me")
async def me(request: Request, response: Response, user: WebUser):
    settings = request.app.state.settings
    if not bearer(request):
        cookie(response, settings, user)
    return identity(user, settings)


@router.post("/logout")
async def logout(response: Response, user: WebUser, db: DB, body: Logout | None = None):
    if body and body.all_devices:
        async with write_transaction(db):
            await db.refresh(user)
            user.token_version += 1
    response.delete_cookie(COOKIE)
    return {"status": "ok"}


@router.post("/change-password")
async def change_password(body: PasswordChange, request: Request, response: Response, user: WebUser, db: DB):
    async with write_transaction(db):
        await db.refresh(user)
        try:
            await asyncio.to_thread(PASSWORDS.verify, user.password_hash, body.current_password)
        except VerificationError:
            raise APIError(401, "AUTH_INVALID_CREDENTIALS", "当前密码错误") from None
        user.password_hash = await asyncio.to_thread(PASSWORDS.hash, body.new_password)
        user.token_version += 1
    cookie(response, request.app.state.settings, user)
    return {"status": "ok"}


@router.post("/ics-token/rotate")
async def rotate_ics(request: Request, response: Response, user: WebUser, db: DB):
    token = secrets.token_urlsafe(32)
    async with write_transaction(db):
        user.ics_token_hash = digest(token)
    domain = request.app.state.settings.noticer_domain
    origin = (
        f"https://{domain}" if domain and not domain.startswith(":") else str(request.base_url).rstrip("/")
    )
    response.headers["Cache-Control"] = "no-store"
    return {"url": f"{origin}/ics/{token}/todos.ics"}
