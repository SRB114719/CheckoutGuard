"""Application factory.

Run locally with: ``uvicorn app.main:create_app --factory``
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api import admin, auth, cart, catalogue, health, orders
from app.core.clock import Clock, SystemClock
from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.core.errors import register_error_handlers
from app.payments.gateway import MockPaymentGateway, PaymentGateway
from app.web import storefront
from app.web.templating import STATIC_DIR

API_PREFIX = "/api/v1"


def create_app(
    settings: Settings | None = None,
    clock: Clock | None = None,
    gateway: PaymentGateway | None = None,
) -> FastAPI:
    """Build an app. Settings, clock, and gateway are injectable so tests control them."""
    settings = settings or Settings()
    engine = create_db_engine(settings.database_url)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        engine.dispose()

    app = FastAPI(title="CheckoutGuard", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = create_session_factory(engine)
    app.state.clock = clock or SystemClock()
    app.state.gateway = gateway or MockPaymentGateway()

    register_error_handlers(app)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    app.include_router(health.router, prefix=API_PREFIX)
    app.include_router(auth.router, prefix=API_PREFIX)
    app.include_router(catalogue.router, prefix=API_PREFIX)
    app.include_router(cart.router, prefix=API_PREFIX)
    app.include_router(orders.router, prefix=API_PREFIX)
    app.include_router(admin.router, prefix=API_PREFIX)
    app.include_router(storefront.router)
    return app
