"""API entry point: the app factory.

`create_app()` builds a fresh FastAPI app from settings, so tests can make one per
case. Uvicorn runs it with `--factory app.main:create_app`.

Routes:
- `/health/live` and `/health/ready`: probes, outside the versioned API.
- `/api/v1/...`: the API. Domain modules add their routers to `api_v1`.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import structlog
from fastapi import APIRouter, FastAPI
from saq import Queue

from app.core import health
from app.core.bff import BffGuardMiddleware
from app.core.config import Settings, get_settings
from app.core.db import Database
from app.core.errors import register_error_handlers
from app.core.limits import BodySizeLimitMiddleware
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.core.outbox import close_queue
from app.core.redis import create_redis
from app.core.services import Services, build_services
from app.modules.admins.router import router as admins_router
from app.modules.admins.security_router import router as admin_security_router
from app.modules.audit.router import router as audit_router
from app.modules.bookings.admin_router import admin_router as bookings_admin_router
from app.modules.bookings.payments_router import router as payments_router
from app.modules.bookings.provider import build_provider
from app.modules.bookings.router import router as bookings_router
from app.modules.catalog.public_router import public_router as catalog_public_router
from app.modules.catalog.router import admin_router as catalog_admin_router
from app.modules.dashboard.router import router as dashboard_router
from app.modules.editorial.public import public_router as editorial_public_router
from app.modules.editorial.router import admin_router as editorial_admin_router
from app.modules.media.router import router as media_router
from app.modules.media.service import MAX_FILE_BYTES
from app.modules.site.router import admin_router as site_admin_router
from app.modules.site.router import public_router as site_public_router
from app.modules.visitors.admin_router import admin_router as visitors_admin_router
from app.modules.visitors.router import router as visitors_router
from app.worker import QUEUE_NAME

API_PREFIX = "/api/v1"

logger = structlog.get_logger(__name__)

# The form around an uploaded file adds a little to its size.
LARGER_BODIES = {("POST", "/api/v1/admin/media"): MAX_FILE_BYTES + 65_536}


def build_api_router() -> APIRouter:
    """The versioned API. Module routers (auth, admin, public, ...) are added here."""
    api = APIRouter(prefix=API_PREFIX)
    api.include_router(visitors_router)
    api.include_router(bookings_router)
    api.include_router(payments_router)
    api.include_router(dashboard_router)
    api.include_router(bookings_admin_router)
    api.include_router(visitors_admin_router)
    api.include_router(admins_router)
    api.include_router(admin_security_router)
    api.include_router(audit_router)
    api.include_router(media_router)
    api.include_router(catalog_admin_router)
    api.include_router(editorial_admin_router)
    api.include_router(site_admin_router)
    api.include_router(site_public_router)
    api.include_router(catalog_public_router)
    api.include_router(editorial_public_router)
    return api


def create_app(settings: Settings | None = None, *, services: Services | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(level=settings.log_level, json=not settings.is_development)
    http_client = httpx.AsyncClient()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.db = Database.from_settings(settings)
        app.state.redis = create_redis(settings)
        app.state.queue = Queue.from_url(str(settings.redis_url), name=QUEUE_NAME)
        logger.info("startup", env=settings.app_env.value)
        try:
            yield
        finally:
            await close_queue(app.state.queue)
            await app.state.redis.aclose()
            await app.state.db.dispose()
            await http_client.aclose()
            await app.state.services.storage.close()
            logger.info("shutdown")

    docs_enabled = not settings.is_production
    app = FastAPI(
        title="Chautari API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )
    app.state.settings = settings
    app.state.services = services or build_services(settings, http_client)
    app.state.payment_provider = build_provider(settings, app.state.services.clock)

    register_error_handlers(app)
    app.include_router(health.router)
    app.include_router(build_api_router())

    # No CORS: the browser never calls this API, only the Next.js server does.
    # Added innermost first: a request passes RequestContext, then the BFF
    # guard, then the body limit.
    app.add_middleware(BodySizeLimitMiddleware, larger=LARGER_BODIES)
    app.add_middleware(BffGuardMiddleware, token=settings.frontend_service_token)
    app.add_middleware(RequestContextMiddleware)
    return app
