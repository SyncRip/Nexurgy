"""Uniform API errors: {"error": {"code", "message", "details"}}."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import exc as sa_exc
from starlette.exceptions import HTTPException as StarletteHTTPException

#: D4: the database did not answer (pool checkout timeout, lost connection, a session that must roll back first). Shown
#: as this fixed text — the driver's own text can carry the host, the user or the SQL — and, over HTTP, as a 503
#: ``database_busy`` with Retry-After so polling clients back off.
DATABASE_ERRORS = (sa_exc.TimeoutError, sa_exc.OperationalError, sa_exc.PendingRollbackError)
DATABASE_BUSY = "the database is busy or unavailable right now; try again shortly"
DATABASE_RETRY_AFTER_S = 5

log = logging.getLogger("partroute.db")


def database_phase(exc: BaseException) -> str:
    """AC06: where a database error happened, read from its structure — never its text, which can carry the host or the
    SQL: ``checkout`` (no pooled connection came free within the pool timeout), ``connect`` (raised while no connection
    existed: a new one could not be opened — name resolution, refused, authentication; no statement was sent; marked by
    ``db._attribute``), ``session`` (the session must first roll back an earlier failure), ``statement`` (the server
    failed or dropped a statement, or the COMMIT / ROLLBACK of an open connection)."""
    if isinstance(exc, sa_exc.TimeoutError):
        return "checkout"
    if isinstance(exc, sa_exc.PendingRollbackError):
        return "session"
    if getattr(exc, "connect_failed", False):
        return "connect"
    return "statement"


class AppError(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def not_found(what: str = "resource") -> AppError:
    # Also used for "exists but you are not a member" so that project ids do not leak.
    return AppError(404, "not_found", f"{what} not found")


def forbidden(message: str = "your project role does not allow this action", **details: Any) -> AppError:
    return AppError(403, "forbidden", message, details)


def conflict(code: str, message: str, **details: Any) -> AppError:
    return AppError(409, code, message, details)


def bad_request(code: str, message: str, **details: Any) -> AppError:
    return AppError(400, code, message, details)


def _body(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "details": details or {}}}


def install_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content=_body(exc.code, exc.message, exc.details))

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {"loc": list(e.get("loc", [])), "msg": e.get("msg", ""), "type": e.get("type", "")}
            for e in exc.errors()
        ]
        return JSONResponse(status_code=422, content=_body("validation_error", "request validation failed", {"errors": errors}))

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {401: "unauthorized", 403: "forbidden", 404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        return JSONResponse(status_code=exc.status_code, content=_body(code, str(exc.detail)), headers=getattr(exc, "headers", None))

    async def _database_busy(request: Request, exc: Exception) -> JSONResponse:
        from .db import holders, pool_stats

        phase = database_phase(exc)
        # The operator log keeps what tells the failures apart: the driver's reason for a connection it could not open
        # (name resolution or refused; no SQL was sent), the SQLSTATE of a statement, who holds a full pool (C14: every
        # holder with its owner, phase and hold time, and each pool's in_use / waiters / max_hold). The response
        # carries the phase only.
        orig, why = getattr(exc, "orig", None), ""
        if phase == "connect":
            why = str(orig).strip().split("\n", 1)[0][:200]
        elif phase == "statement":
            why = f"sqlstate {getattr(orig, 'sqlstate', None)}"
        elif phase == "checkout":
            why = f"held: {holders()} pools: {pool_stats()}"
        log.warning("database unavailable on %s %s: %s %s %s", request.method, request.url.path, phase, type(exc).__name__, why)
        return JSONResponse(status_code=503, content=_body("database_busy", DATABASE_BUSY, {"type": type(exc).__name__, "phase": phase}),
                            headers={"Retry-After": str(DATABASE_RETRY_AFTER_S)})

    for database_error in DATABASE_ERRORS:
        app.add_exception_handler(database_error, _database_busy)
