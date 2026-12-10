"""FastAPI application factory for Marginalia."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from fastapi import Depends, FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import Settings
from app.db import run_migrations
from app.dependencies import AuthenticatedSession, get_current_session
from app.security import utc_now
from app.routers import auth, concept_map, courses, daily_sets, engine, parameters, pools, students

def _sanitize_validation_errors(errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip sensitive input values such as passwords and access codes from 422 errors."""
    sensitive_fields = ("password", "access_code")
    sanitized: list[dict[str, Any]] = []
    for err in errors:
        cleaned = dict(err)
        loc = cleaned.get("loc", ())
        if any(field in str(part).lower() for part in loc for field in sensitive_fields):
            cleaned.pop("input", None)
        elif isinstance(cleaned.get("input"), dict):
            redacted = dict(cleaned["input"])
            for field in sensitive_fields:
                if field in redacted:
                    redacted[field] = "[REDACTED]"
            cleaned["input"] = redacted
        sanitized.append(cleaned)
    return sanitized


def create_app(
    settings: Settings | None = None,
    clock: Callable[[], datetime] = utc_now,
) -> FastAPI:
    """Create and configure the Marginalia FastAPI application."""
    active_settings = settings or Settings()
    run_migrations(active_settings.db_path, active_settings.migrations_dir)

    application = FastAPI(
        title="Marginalia API",
        version="3.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    application.state.settings = active_settings
    application.state.clock = clock

    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(active_settings.allow_origins),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": _sanitize_validation_errors(list(exc.errors()))},
        )

    @application.get("/openapi.json", include_in_schema=False)
    def get_openapi_schema(
        _auth: AuthenticatedSession = Depends(get_current_session),
    ) -> JSONResponse:
        return JSONResponse(application.openapi())
    
    @application.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        parts = []
        for err in exc.errors():
            loc = [str(x) for x in err.get("loc", []) if x != "body"]
            field = ".".join(loc).replace("_", " ").capitalize()
            msg = err.get("msg", "Invalid input").replace("Value error, ", "")
            parts.append(f"{field}: {msg}" if field else msg)
        return JSONResponse(status_code=422, content={"detail": "; ".join(parts)})
    
    application.include_router(auth.router)
    application.include_router(students.router)
    application.include_router(parameters.router)
    application.include_router(courses.router)
    application.include_router(engine.router)
    application.include_router(pools.router)
    application.include_router(daily_sets.router)
    application.include_router(concept_map.router)

    return application


app = create_app()
