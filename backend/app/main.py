import asyncio
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from posixpath import normpath

import httpx
from alembic.config import Config
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import select, update
from starlette.exceptions import HTTPException

from alembic import command
from app.adapters.registry import PullRegistry
from app.api import agent, auth, channels, ics, internal_ingest, settings, todos
from app.api.common import APIError
from app.config import Settings
from app.db.models import Adapter, AuthUser, Base, Batch, NotificationRule
from app.db.security import PASSWORDS, digest
from app.db.session import make_engine, now, sessions, write_transaction
from app.services.llm_client import LLMClient
from app.services.notifier import Notifier
from app.tasks.scheduler import start

VERSION = "0.1.0"


def migrate(url):
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.attributes["database_url"] = url
    command.upgrade(cfg, "head")


async def seed(factory, config, pull_registry):
    async with factory() as db, write_transaction(db):
        if await db.scalar(select(AuthUser.id)) is None:
            password_hash = await asyncio.to_thread(
                PASSWORDS.hash, config.noticer_admin_init_password.get_secret_value()
            )
            db.add(
                AuthUser(
                    username=config.noticer_admin_username,
                    password_hash=password_hash,
                    ics_token_hash=digest(secrets.token_urlsafe(32)),
                )
            )
        if await db.scalar(select(NotificationRule.id)) is None:
            db.add(NotificationRule())
        platforms = {
            "wechat_linux": ("微信", "push"),
            "dingtalk": ("钉钉", "push"),
            "chaoxing": ("学习通", "pull"),
        }
        for platform in pull_registry.adapters:
            platforms[platform] = (platforms.get(platform, (platform,))[0], "pull")
        for platform, (label, mode) in platforms.items():
            row = await db.scalar(select(Adapter).where(Adapter.platform == platform))
            if row is None:
                row = Adapter(
                    platform=platform,
                    display_name=label,
                    ingest_mode=mode,
                    is_enabled=False,
                    token_hash=digest(secrets.token_urlsafe(32)),
                )
                db.add(row)
            if platform in pull_registry.adapters:
                row.is_enabled = True
                row.ingest_mode = "pull"
            elif platform == "wechat_linux":
                row.ingest_mode = "push"
                row.is_enabled = config.noticer_adapter_token is not None
                if config.noticer_adapter_token:
                    row.token_hash = digest(config.noticer_adapter_token.get_secret_value())
                row.endpoint_url = config.wechat_bridge_url or None
        if config.scheduler_enabled:
            # Production runs one scheduler. Reclaim interrupted work after a restart.
            await db.execute(
                update(Batch)
                .where(Batch.status == "processing")
                .values(
                    status="accumulating",
                    window_expires_at=now(),
                )
            )
        await db.flush()
        return await db.scalar(select(NotificationRule))


def create_app(config: Settings | None = None, transport=None, pull_registry: PullRegistry | None = None):
    @asynccontextmanager
    async def lifespan(application):
        runtime = config or Settings()
        engine = make_engine(runtime.database_url, runtime.sqlite_cache_size_kb)
        state = application.state
        try:
            if engine.url.database == ":memory:":
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)
            else:
                await asyncio.to_thread(migrate, runtime.database_url)
            state.settings = runtime
            state.sessions = sessions(engine)
            state.limiter = auth.LoginLimiter()
            state.pull_registry = pull_registry or PullRegistry()
            rule = await seed(state.sessions, runtime, state.pull_registry)
            async with httpx.AsyncClient(transport=transport, trust_env=False) as http:
                state.llm = LLMClient(http, state.sessions)
                state.notifier = Notifier(state.sessions, runtime, http)
                state.scheduler = start(state, rule) if runtime.scheduler_enabled else None
                if state.scheduler:
                    state.pull_registry.schedule(state.scheduler, state)
                try:
                    yield
                finally:
                    if state.scheduler:
                        state.scheduler.shutdown(wait=False)
                        await asyncio.sleep(0)
        finally:
            await engine.dispose()

    return build_app("local", lifespan=lifespan)


def create_public_app(shared_state):
    return build_app("public", shared_state=shared_state)


def create_ingest_app(shared_state):
    return build_app("ingest", shared_state=shared_state)


FORWARDING_HEADERS = ("x-forwarded-for", "cf-connecting-ip", "tailscale-user-login", "forwarded")


def under(path, prefix):
    return path == prefix or path.startswith(prefix + "/")


def blocked_request(scope, surface, headers):
    path = scope["path"]
    normalized = normpath("/" + path.lstrip("/"))
    private = any(
        under(candidate, prefix)
        for candidate in (path, normalized)
        for prefix in ("/internal", "/api/v1/agent")
    )
    if surface == "local":
        return private and any(header in headers for header in FORWARDING_HEADERS)
    if surface == "ingest":
        return not (under(path, "/internal/v1") and under(normalized, "/internal/v1"))
    return private or any(
        candidate.startswith(("/docs", "/redoc", "/openapi.json")) for candidate in (path, normalized)
    )


def build_app(surface, lifespan=None, shared_state=None):
    app = FastAPI(
        title="Noticer", version=VERSION, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    if shared_state is not None:
        app.state = shared_state

    @app.middleware("http")
    async def request_context(request, call_next):
        request.state.request_id = secrets.token_hex(12)
        if blocked_request(request.scope, surface, request.headers):
            response = error(request, 403, "FORBIDDEN_INTERNAL_ROUTE", "此监听端口禁止访问该接口")
        else:
            response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        if request.url.path.startswith(("/api/", "/internal/")):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    def error(request, status, code, message, details=None):
        result = {"code": code, "message": message}
        if details is not None:
            result["details"] = details
        return JSONResponse({"error": result, "request_id": request.state.request_id}, status_code=status)

    @app.exception_handler(APIError)
    async def api_error(request, exc):
        return error(request, exc.status, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Avoid echoing any passwords, model credentials or message contents from rejected input.
        details = [{"loc": item["loc"], "type": item["type"]} for item in exc.errors()]
        return error(request, 422, "VALIDATION_ERROR", "请求参数校验失败", details)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        response = error(request, exc.status_code, "HTTP_ERROR", str(exc.detail))
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    if surface == "ingest":
        app.include_router(internal_ingest.router)
        return app

    @app.get("/api/v1/health")
    async def health():
        return {"status": "ok", "version": VERSION}

    for module in (auth, channels, todos, settings, ics):
        app.include_router(module.router)
    if surface == "local":
        app.include_router(agent.router)
        app.include_router(internal_ingest.router)

    @app.get("/{route:path}", include_in_schema=False)
    async def frontend(route: str, request: Request):
        if route.split("/", 1)[0] in {"api", "internal", "ics", "docs", "redoc", "openapi.json"}:
            raise APIError(404, "NOT_FOUND", "未找到接口")
        root = request.app.state.settings.frontend_dist.resolve()
        target = (root / route).resolve()
        if target.is_relative_to(root) and target.is_file():
            return FileResponse(target)
        if route.startswith("assets/") or not (root / "index.html").is_file():
            raise APIError(404, "NOT_FOUND", "未找到页面资源")
        return FileResponse(root / "index.html", headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
