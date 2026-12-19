"""In-process Uvicorn live_server and guarded headless Chromium Playwright fixtures."""

import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from playwright.sync_api import Browser, BrowserContext, ConsoleMessage, Page, sync_playwright

from app.core.clock import FixedClock
from app.core.config import Settings
from app.main import create_app
from app.payments import MockPaymentGateway
from app.seed.demo_data import seed_demo_data
from tests.conftest import run_migrations

UI_START_TIME = datetime(2026, 12, 19, 14, 0, tzinfo=UTC)


class _ThreadedUvicornServer(uvicorn.Server):
    """Uvicorn server safe to run in a background test thread without signal hooks."""

    def install_signal_handlers(self) -> None:
        return


@dataclass(frozen=True)
class LiveServerHandle:
    base_url: str
    app: FastAPI
    clock: FixedClock
    gateway: MockPaymentGateway
    settings: Settings


def _is_unexpected_console_error(msg: ConsoleMessage) -> bool:
    if msg.type != "error":
        return False
    location_url = (msg.location or {}).get("url") or ""
    if "/static/" in location_url:
        return True
    text = msg.text or ""
    if text.startswith("Failed to load resource: the server responded with a status of "):
        # Never allow an unexpected HTTP 500 Internal Server Error during UI runs.
        return "status of 500" in text
    return True


@pytest.fixture
def live_server(tmp_path: Path) -> Iterator[LiveServerHandle]:
    """Boot the FastAPI app on a free localhost port against a migrated, seeded SQLite DB."""
    db_url = f"sqlite:///{(tmp_path / 'ui_e2e.db').as_posix()}"
    run_migrations(db_url)

    clock = FixedClock(UI_START_TIME)
    gateway = MockPaymentGateway()
    settings = Settings(environment="test", database_url=db_url)
    app = create_app(settings=settings, clock=clock, gateway=gateway)
    with app.state.session_factory() as db:
        seed_demo_data(db, clock=clock)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = int(sock.getsockname()[1])
    base_url = f"http://127.0.0.1:{port}"

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        access_log=False,
        timeout_keep_alive=1,
    )
    server = _ThreadedUvicornServer(config=config)
    thread = threading.Thread(
        target=server.run,
        kwargs={"sockets": [sock]},
        name=f"checkoutguard-ui-{port}",
        daemon=True,
    )
    thread.start()

    try:
        deadline = time.monotonic() + 10.0
        ready = False
        while time.monotonic() < deadline:
            if not thread.is_alive():
                raise RuntimeError("Uvicorn live_server thread exited before becoming ready.")
            try:
                res = httpx.get(f"{base_url}/api/v1/health", timeout=0.5)
                if res.status_code == 200:
                    ready = True
                    break
            except httpx.HTTPError:
                time.sleep(0.05)
        if not ready:
            raise RuntimeError("Timed out waiting for Uvicorn live_server /api/v1/health.")

        yield LiveServerHandle(
            base_url=base_url,
            app=app,
            clock=clock,
            gateway=gateway,
            settings=settings,
        )
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
        if thread.is_alive():
            server.force_exit = True
            thread.join(timeout=2.0)
        try:
            sock.close()
        except OSError:
            pass
        app.state.engine.dispose()
        assert not thread.is_alive(), "Uvicorn live_server thread failed to terminate cleanly."


@pytest.fixture(scope="session")
def playwright_browser() -> Iterator[Browser]:
    """Launch a single headless Chromium instance for the UI test session."""
    with sync_playwright() as pw:
        pw.selectors.set_test_id_attribute("data-testid")
        browser = pw.chromium.launch(headless=True)
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def ui_page_factory(
    playwright_browser: Browser,
    live_server: LiveServerHandle,
) -> Iterator[Callable[[], Page]]:
    """Create isolated BrowserContext pages guarded against pageerror and console.error."""
    contexts: list[BrowserContext] = []
    page_errors: list[str] = []
    console_errors: list[str] = []

    def _make_page() -> Page:
        ctx = playwright_browser.new_context(base_url=live_server.base_url)
        contexts.append(ctx)
        page = ctx.new_page()
        page.on("pageerror", lambda exc: page_errors.append(f"Uncaught pageerror: {exc}"))
        page.on(
            "console",
            lambda msg: (
                console_errors.append(f"Console error ({msg.location}): {msg.text}")
                if _is_unexpected_console_error(msg)
                else None
            ),
        )
        return page

    try:
        yield _make_page
    finally:
        for ctx in reversed(contexts):
            ctx.close()

    assert not page_errors, "\n".join(page_errors)
    assert not console_errors, "\n".join(console_errors)


@pytest.fixture
def ui_page(ui_page_factory: Callable[[], Page]) -> Page:
    """Default isolated Playwright Page bound to ``live_server``."""
    return ui_page_factory()
