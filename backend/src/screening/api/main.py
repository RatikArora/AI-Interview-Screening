"""FastAPI application.

Two authentication planes meet here and must never be conflated:

    /api/v1/recruiter/*   recruiting staff, Google Workspace SSO, full access
    /api/v1/interview/*   external candidates, single-use signed link, no SSO

A candidate must never be able to reach a recruiter route, and a candidate link
must never become a session cookie. Keeping the planes in separate routers with
separate dependencies is what makes that reviewable.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from screening.api.routers import auth, candidate, recruiter
from screening.core.config import settings
from screening.core.errors import AppError
from screening.core.logging import bind_context, clear_context, configure_logging, get_logger
from screening.db.session import async_engine
from screening.services.issues import record_issue

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    settings.validate_for_production()
    logger.info("api_starting", env=settings.app_env)
    yield
    await async_engine.dispose()
    logger.info("api_stopped")


app = FastAPI(
    title="AI Interview Screening Platform",
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs" if settings.is_local else None,
    redoc_url=None,
    openapi_url="/openapi.json" if settings.is_local else None,
)

# Both frontends are named explicitly. Credentials are allowed because the
# recruiter session is a cookie, and a wildcard origin with credentials would
# let any site on the internet make authenticated calls as a signed-in recruiter.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.candidate_app_url, settings.recruiter_app_url],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


app.include_router(auth.router)
app.include_router(recruiter.router)
app.include_router(candidate.router)


@app.middleware("http")
async def request_context(request: Request, call_next: Any) -> Any:
    """Tag every log line in a request with the same id.

    Interview debugging almost always starts from one candidate complaining
    about one moment, so correlating across API, worker and agent matters more
    here than it would in a CRUD service.
    """
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
    bind_context(request_id=request_id, path=request.url.path)
    try:
        response = await call_next(request)
    finally:
        clear_context()
    response.headers["x-request-id"] = request_id
    return response


# Set on every response rather than relying on the CDN in front, because the
# API is reachable on its own domain too — the Vercel rewrite is a convenience,
# not a boundary.
_SECURITY_HEADERS = {
    # Nothing here is meant to be framed. The recruiter console carries a
    # session cookie, so a frame is a clickjacking primitive.
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    # The candidate's interview URL carries their invite token in the query
    # string. Without this, following any outbound link hands that token to the
    # destination in the Referer header.
    "Referrer-Policy": "no-referrer",
    # This API answers JSON to a separate frontend; it never needs a camera, a
    # microphone or a location, whatever a compromised dependency might ask for.
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    # Nothing is rendered from this origin, so the strictest policy is also the
    # correct one. It matters because an API that echoes attacker text into an
    # error body is otherwise one content-type slip from being an XSS vector.
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; sandbox",
}


@app.middleware("http")
async def security_headers(request: Request, call_next: Any) -> Any:
    response = await call_next(request)
    for header, value in _SECURITY_HEADERS.items():
        response.headers.setdefault(header, value)
    return response


@app.exception_handler(AppError)
async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
    """One place that turns internal errors into responses.

    Non-public errors are deliberately opaque: a candidate hitting an invite
    route must not learn whether an interview id exists.
    """
    if exc.http_status >= 500:
        logger.error("request_failed", code=exc.code, message=exc.message, **exc.context)
        kind = "storage_unreachable" if exc.code == "storage_error" else "server_error"
        await record_issue(kind, f"{_request.url.path}: {exc.message}")
    else:
        logger.info("request_rejected", code=exc.code, message=exc.message)

    body = (
        exc.to_dict()
        if exc.public or settings.is_local
        else {"code": exc.code, "message": "Something went wrong on our side."}
    )
    return JSONResponse(status_code=exc.http_status, content=body)


@app.exception_handler(Exception)
async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    """Anything nobody anticipated: logged, tracked, and never leaked."""
    logger.exception("unhandled_error", path=request.url.path)
    await record_issue("server_error", f"{request.url.path}: {type(exc).__name__}: {exc}")
    return JSONResponse(
        status_code=500,
        content={"code": "internal_error", "message": "Something went wrong on our side."},
    )


@app.get("/health", tags=["ops"])
async def health() -> dict[str, str]:
    """Liveness only. Deliberately does not touch the database.

    A health check that fails when Postgres blips causes the orchestrator to
    kill containers that are about to recover. Dependency health belongs in
    /ready.
    """
    return {"status": "ok", "version": app.version}


@app.get("/ready", tags=["ops"])
async def ready() -> JSONResponse:
    """Readiness: can this instance actually serve traffic?"""
    from sqlalchemy import text

    checks: dict[str, str] = {}
    try:
        async with async_engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        checks["database"] = "ok"
    # A probe reports failure; it never raises.
    except Exception as exc:
        checks["database"] = f"error: {type(exc).__name__}"

    healthy = all(value == "ok" for value in checks.values())
    return JSONResponse(status_code=200 if healthy else 503, content={"checks": checks})


__all__ = ["app"]
