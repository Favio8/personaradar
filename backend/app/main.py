import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from starlette.concurrency import run_in_threadpool

from app.api.router import build_api_router
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.timezone import BeijingJSONResponse
from app.db.session import SessionLocal
from app.schemas.support import SupportError
from app.services.single_user import initialize_local_scholar

logger = logging.getLogger(__name__)


def _warn_insecure_defaults(settings: Settings) -> None:
    """Surface default/placeholder credentials outside production.

    Production is hard-blocked by the settings validator; this catches
    dev/staging instances that get exposed while still on the shipped defaults.
    """
    if settings.app_env == "production":
        return
    if settings.admin_api_token.get_secret_value() in {"", "change-me"}:
        logger.warning("ADMIN_API_TOKEN is using the insecure default; set a strong token.")
    if settings.admin_initial_password.get_secret_value() in {"", "research-radar-admin"}:
        logger.warning(
            "ADMIN_INITIAL_PASSWORD is using the insecure default; set a strong password."
        )
    if not settings.admin_session_secret.get_secret_value():
        logger.warning("ADMIN_SESSION_SECRET is not set; sessions are signed with ADMIN_API_TOKEN.")


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    _warn_insecure_defaults(settings)

    def initialize_workspace() -> None:
        with SessionLocal.begin() as session:
            initialize_local_scholar(session, settings)

    @asynccontextmanager
    async def lifespan(_application: FastAPI) -> AsyncIterator[None]:
        if settings.single_user_mode:
            await run_in_threadpool(initialize_workspace)
        yield

    application = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
        # Serialize JSON timestamps as Beijing time (+08:00) by default.
        default_response_class=BeijingJSONResponse,
    )
    if settings.single_user_mode:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=[
                "http://tauri.localhost",
                "https://tauri.localhost",
                "tauri://localhost",
                "http://localhost:3000",
                "http://127.0.0.1:3000",
                "http://localhost:5173",
                "http://127.0.0.1:5173",
            ],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    application.include_router(build_api_router(single_user_mode=settings.single_user_mode))

    @application.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> Response:
        if request.url.path.startswith("/api/member/workspace-settings"):
            # Validation errors can carry the original body, including an API key.
            errors = [{"loc": error["loc"], "msg": error["msg"]} for error in exc.errors()]
            return BeijingJSONResponse(status_code=422, content={"detail": errors})
        return await request_validation_exception_handler(request, exc)

    @application.exception_handler(SupportError)
    async def support_error(request: Request, exc: SupportError) -> Response:
        return BeijingJSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message, "code": exc.code, **exc.details},
        )

    @application.middleware("http")
    async def private_responses(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        path = request.url.path
        if path.startswith(
            (
                "/api/admin/hot",
                "/api/member/hot",
                "/api/member/support",
                "/api/admin/support",
                "/api/agent/support",
                "/api/member/workspace-settings",
            )
        ) or (
            path.startswith(("/api/member/lab-directions/", "/api/admin/lab-directions/"))
            and "/knowledge-entries" in path
        ):
            response.headers["Cache-Control"] = "private, no-store"
        return response

    return application


app = create_app()
