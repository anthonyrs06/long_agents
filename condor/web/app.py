from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from condor.web.routes import (
    agents,
    archived,
    auth,
    backtesting,
    bots,
    chat_ws,
    controller_performance,
    executors,
    market,
    portfolio,
    positions,
    reports,
    routines,
    servers,
    settings,
    transcribe,
    webhook_health,
    webhook_strategies,
    webhooks,
    ws,
)

log = logging.getLogger(__name__)


def _build_cors_origins() -> list[str]:
    """Build CORS allowed origins from env, including WEB_URL for Tailscale/VPS deployments."""
    web_url = os.environ.get("WEB_URL", "").strip().rstrip("/")
    web_port = int(os.environ.get("WEB_PORT", "8088") or "8088")
    origins = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        f"http://localhost:{web_port}",
    ]
    if web_url:
        parsed = urlparse(web_url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin not in origins:
            origins.append(origin)
    return origins


async def _start_durable_webhook_runtime(app: FastAPI) -> None:
    """Open SQLite, import legacy, reconcile, then start worker (non-legacy modes)."""
    from condor.webhook.adapter import build_adapter
    from condor.webhook.config import load_webhook_settings
    from condor.webhook.reconciler import ExecutorReconciler
    from condor.webhook.repository import get_webhook_repository
    from condor.webhook.runtime import get_mid_for_strategy
    from condor.webhook.store import StrategyStore
    from condor.webhook.worker import WebhookWorker, set_webhook_worker

    settings = load_webhook_settings()
    app.state.webhook_settings = settings
    if settings.execution_mode == "legacy":
        return

    repo = get_webhook_repository()
    try:
        repo.import_legacy()
    except Exception:
        log.exception("legacy webhook import failed")

    if not repo.integrity_ok():
        log.error("webhook SQLite integrity check failed — consumption stays gated")
        return

    def _list_strategies():
        out = []
        for s in StrategyStore().list():
            out.append(
                {
                    "strategy_id": s.strategy_id,
                    "server": s.server,
                    "controller_id": s.controller_id,
                    "connector_name": s.connector_name,
                    "trading_pair": s.trading_pair,
                    "max_open_positions": s.max_open_positions,
                    "enabled": s.enabled,
                }
            )
        return out

    async def _fetch_positions(server: str):
        from condor.fetchers.positions import fetch_positions
        from condor.webhook.runtime import _get_client

        client = await _get_client(server)
        return await fetch_positions(client)

    adapter = build_adapter()
    reconciler = ExecutorReconciler(
        repo=repo,
        adapter=adapter,
        settings=settings,
        list_strategies=_list_strategies,
        fetch_positions=_fetch_positions,
    )
    try:
        await reconciler.startup_reconcile()
    except Exception:
        log.exception("webhook startup reconcile failed — worker will not consume")

    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=reconciler,
        settings=settings,
        get_mid=get_mid_for_strategy,
        fetch_positions=_fetch_positions,
    )
    set_webhook_worker(worker)
    app.state.webhook_wake = worker.wake_event
    app.state.webhook_worker = worker
    app.state.webhook_reconciler = reconciler
    worker.start()

    async def _reconcile_loop() -> None:
        while True:
            try:
                await reconciler.tick()
            except Exception:
                log.exception("webhook reconciler tick failed")
            await asyncio.sleep(max(1.0, float(settings.reconcile_poll_sec)))

    app.state.webhook_reconcile_task = asyncio.create_task(
        _reconcile_loop(), name="webhook-reconciler"
    )


async def _stop_durable_webhook_runtime(app: FastAPI) -> None:
    from condor.webhook.worker import get_webhook_worker, set_webhook_worker

    task = getattr(app.state, "webhook_reconcile_task", None)
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    worker = get_webhook_worker()
    if worker is not None:
        await worker.stop()
        set_webhook_worker(None)


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Legacy close watcher (still useful for ledger exit events in legacy mode)
        try:
            from condor.webhook.watcher import get_close_watcher

            get_close_watcher().start()
        except Exception:
            log.exception("webhook close watcher failed to start")

        try:
            await _start_durable_webhook_runtime(app)
        except Exception:
            log.exception("durable webhook runtime failed to start")

        yield

        try:
            await _stop_durable_webhook_runtime(app)
        except Exception:
            log.exception("durable webhook runtime shutdown failed")
        try:
            from condor.webhook.watcher import get_close_watcher

            get_close_watcher().stop()
        except Exception:
            pass

    app = FastAPI(title="Condor Dashboard API", version="0.1.0", lifespan=lifespan)

    # CORS – allow Vite dev server, local origins, and WEB_URL origin (e.g. Tailscale hostname)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_build_cors_origins(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ── API routes ──
    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(servers.router, prefix="/api/v1")
    app.include_router(portfolio.router, prefix="/api/v1")
    app.include_router(bots.router, prefix="/api/v1")
    app.include_router(controller_performance.router, prefix="/api/v1")
    app.include_router(archived.router, prefix="/api/v1")
    app.include_router(executors.router, prefix="/api/v1")
    app.include_router(positions.router, prefix="/api/v1")
    app.include_router(backtesting.router, prefix="/api/v1")
    app.include_router(market.router, prefix="/api/v1")
    app.include_router(ws.router, prefix="/api/v1")
    app.include_router(agents.router, prefix="/api/v1")
    app.include_router(routines.router, prefix="/api/v1")
    app.include_router(reports.router, prefix="/api/v1")
    app.include_router(settings.router, prefix="/api/v1")
    app.include_router(chat_ws.router, prefix="/api/v1")
    app.include_router(transcribe.router, prefix="/api/v1")
    app.include_router(webhook_strategies.router, prefix="/api/v1")
    app.include_router(webhook_health.router, prefix="/api/v1")
    app.include_router(webhooks.router, prefix="/api/v1")

    # ── Serve report HTML files ──
    reports_dir = Path(__file__).resolve().parent.parent.parent / "reports"
    reports_dir.mkdir(exist_ok=True)
    app.mount("/reports", StaticFiles(directory=str(reports_dir)), name="reports")

    # ── Serve built frontend (production) ──
    dist = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
    if dist.is_dir():
        index_html = dist / "index.html"
        app.mount("/assets", StaticFiles(directory=str(dist / "assets")), name="static-assets")

        @app.get("/{full_path:path}")
        async def serve_spa(request: Request, full_path: str):
            """SPA fallback: serve index.html for all non-API routes."""
            file_path = dist / full_path
            if full_path and file_path.is_file():
                return FileResponse(file_path)
            return FileResponse(index_html)

    return app
