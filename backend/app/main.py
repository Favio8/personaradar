import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from starlette.concurrency import run_in_threadpool

from app.api.router import build_api_router
from app.api.security import is_trusted_proxy_request
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.timezone import BeijingJSONResponse
from app.db.session import SessionLocal
from app.schemas.support import SupportError
from app.services.single_user import initialize_local_scholar

logger = logging.getLogger(__name__)

_TAURI_ORIGINS: tuple[str, ...] = (
    "http://tauri.localhost",
    "https://tauri.localhost",
    "tauri://localhost",
)
_DEV_ORIGINS: tuple[str, ...] = (
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
)
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _single_user_allowed_origins(settings: Settings) -> list[str]:
    origins = list(_TAURI_ORIGINS)
    if settings.app_env == "development" and not settings.desktop_managed:
        origins.extend(_DEV_ORIGINS)
    return origins


def _single_user_allowed_hosts(settings: Settings) -> frozenset[str]:
    hosts: set[str] = set(_LOOPBACK_HOSTS)
    if settings.app_env == "test":
        hosts.add("testserver")
    if settings.admin_frontend_url:
        try:
            parsed = urlsplit(settings.admin_frontend_url.strip())
            if parsed.hostname:
                hosts.add(parsed.hostname.rstrip(".").lower())
        except ValueError:
            pass
    for entry in (settings.single_user_allowed_hosts or "").split(","):
        token = entry.strip()
        if not token:
            continue
        if "://" in token:
            try:
                parsed = urlsplit(token)
                token = parsed.hostname or ""
            except ValueError:
                continue
        else:
            if token.startswith("[") and "]" in token:
                token = token[1 : token.index("]")]
            elif token.count(":") == 1:
                token = token.split(":", 1)[0]
        normalized = token.rstrip(".").lower()
        if normalized:
            hosts.add(normalized)
    return frozenset(hosts)


def _request_host_name(request: Request) -> str | None:
    raw_host = (request.headers.get("host") or "").strip()
    if not raw_host:
        return None
    try:
        parsed = urlsplit(f"http://{raw_host}")
    except ValueError:
        return None
    if parsed.username is not None or parsed.password is not None or not parsed.hostname:
        return None
    return parsed.hostname.rstrip(".").lower()


def _is_allowed_single_user_host(
    request: Request, allowed_hosts: frozenset[str]
) -> bool:
    hostname = _request_host_name(request)
    if hostname is None:
        return False
    if hostname in allowed_hosts:
        return True
    # Allow Starlette's in-process ASGI TestClient ("testclient" is never a TCP IP).
    return bool(
        hostname == "testserver" and request.client and request.client.host == "testclient"
    )


def _effective_request_scheme(request: Request, settings: Settings) -> str:
    if is_trusted_proxy_request(request, settings):
        raw_proto = request.headers.get("x-forwarded-proto") or ""
        forwarded = raw_proto.split(",", 1)[0].strip().lower()
        if forwarded in {"http", "https"}:
            return forwarded
    return (request.url.scheme or "http").lower()


def _origin_key(raw: str) -> tuple[str, str, int | None] | None:
    try:
        parsed = urlsplit(raw.strip())
    except ValueError:
        return None
    if not parsed.scheme or not parsed.hostname:
        return None
    scheme = parsed.scheme.lower()
    port = parsed.port
    if port is None:
        if scheme == "http":
            port = 80
        elif scheme == "https":
            port = 443
    return (scheme, parsed.hostname.rstrip(".").lower(), port)


def _is_allowed_single_user_origin(
    origin: str,
    request: Request,
    allowed_origin_keys: frozenset[tuple[str, str, int | None]],
    allowed_hosts: frozenset[str],
    settings: Settings,
) -> bool:
    key = _origin_key(origin)
    if key is None:
        return False
    if key in allowed_origin_keys:
        return True
    if not _is_allowed_single_user_host(request, allowed_hosts):
        return False
    host = (request.headers.get("host") or "").strip()
    if host:
        same_origin = _origin_key(f"{_effective_request_scheme(request, settings)}://{host}")
        if same_origin is not None and key == same_origin:
            return True
    return False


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
        allowed_origins = _single_user_allowed_origins(settings)
        allowed_origin_keys = frozenset(
            key for origin in allowed_origins if (key := _origin_key(origin)) is not None
        )
        allowed_hosts = _single_user_allowed_hosts(settings)
        application.add_middleware(
            CORSMiddleware,
            allow_origins=allowed_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

        @application.middleware("http")
        async def single_user_csrf_guard(
            request: Request, call_next: Callable[[Request], Awaitable[Response]]
        ) -> Response:
            if not _is_allowed_single_user_host(request, allowed_hosts):
                return BeijingJSONResponse(
                    status_code=400,
                    content={"detail": "Invalid host header"},
                )
            if request.method in _MUTATING_METHODS:
                origin = request.headers.get("origin")
                sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
                if origin is not None:
                    if not _is_allowed_single_user_origin(
                        origin, request, allowed_origin_keys, allowed_hosts, settings
                    ):
                        return BeijingJSONResponse(
                            status_code=403,
                            content={"detail": "Cross-site request blocked"},
                        )
                elif sec_fetch_site == "cross-site":
                    return BeijingJSONResponse(
                        status_code=403,
                        content={"detail": "Cross-site request blocked"},
                    )
            return await call_next(request)
    application.include_router(build_api_router(single_user_mode=settings.single_user_mode))

    @application.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> Response:
        # Never echo raw request ``input`` in 422 responses, which may contain passwords or keys.
        errors = [
            {"loc": error["loc"], "msg": error["msg"], "type": error.get("type", "value_error")}
            for error in exc.errors()
        ]
        return BeijingJSONResponse(status_code=422, content={"detail": errors})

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
                "/api/admin/auth",
                "/api/member/auth",
                "/api/member/zotero",
                "/api/admin/hot",
                "/api/member/hot",
                "/api/member/support",
                "/api/admin/support",
                "/api/agent/support",
                "/api/member/workspace-settings",
            )
        ) or (
            path.startswith(("/api/member/lab-directions/", "/api/admin/lab-directions/"))
            and ("/knowledge-entries" in path or "/materials/" in path)
        ):
            response.headers["Cache-Control"] = "private, no-store"
        if path.startswith("/api/"):
            response.headers.setdefault(
                "Content-Security-Policy", "default-src 'none'; frame-ancestors 'self'"
            )
        return response

    return application


app = create_app()
