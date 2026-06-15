"""PolyLiquidBot entry point.

Boots (in this priority order):
  1. Logging + secret filter
  2. SQLite databases (paper + approvals)
  3. FastAPI health/status API (background thread via uvicorn)
  4. APScheduler background scan (persist snapshots; never trades)
  5. Telegram polling control panel (foreground)

The process exits if Telegram is not configured — the bot is useless without
its control panel. The API + scheduler alone can be run by importing this
module's helpers from a script if ever needed.

Safety: on startup we *force disarm* the executor regardless of env, so a
stale ``MAINNET_EXECUTION_ARMED=true`` from a crashed container can never
auto-arm a fresh process.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
import threading
from typing import Optional

from .config import Settings, get_settings
from .execution.approvals import disarm
from .logging_utils import configure_logging, get_logger
from .storage.db import get_database

log = get_logger(__name__)


def _force_safe_startup() -> None:
    """Always begin disarmed; clear dangerous env mirrors."""
    disarm()
    # Reset the most dangerous envs to their safe defaults so a stale .env or
    # docker env can't silently enable live trading on boot.
    for key, val in (
        ("LIVE_TRADING_ENABLED", "false"),
        ("MAINNET_ENABLED", "false"),
        ("MAINNET_EXECUTION_ARMED", "false"),
        ("MAINNET_APPROVE_LIVE_ORDER", "false"),
        ("MAINNET_APPROVE_ID", ""),
    ):
        if os.environ.get(key) not in (None, "", val):
            log.warning(
                "startup: overriding %s=%r → %r (safe default)",
                key, os.environ.get(key), val,
            )
        os.environ[key] = val
    # Force paper mode unless explicitly configured to live elsewhere.
    if os.environ.get("TRADING_MODE", "paper").lower() not in ("paper", "live"):
        os.environ["TRADING_MODE"] = "paper"


def _start_api_server(host: str = "0.0.0.0", port: int = 8080) -> threading.Thread:
    """Run the FastAPI app in a daemon thread via uvicorn."""
    import uvicorn

    def _run() -> None:
        try:
            uvicorn.run(
                "polymarket_lp_bot.api.server:app",
                host=host,
                port=port,
                log_level="warning",
                access_log=False,
            )
        except Exception as exc:  # noqa: BLE001
            log.error("API server crashed: %s", exc)

    t = threading.Thread(target=_run, name="uvicorn-api", daemon=True)
    t.start()
    log.info("API server thread started on %s:%s", host, port)
    return t


def _start_scheduler() -> "BackgroundScheduler":  # type: ignore[name-defined]
    """Start APScheduler to periodically persist scan snapshots.

    The scheduler NEVER places orders (paper or mainnet). It only refreshes the
    ``scan_snapshots`` table so the API and Telegram stay current.
    """
    from apscheduler.schedulers.background import BackgroundScheduler
    from .scanner import persist_scan_snapshot, scan_opportunities
    from .monitoring.commands import is_paused

    def _job() -> None:
        if is_paused():
            log.debug("scheduler: paused, skipping scan")
            return
        try:
            settings = get_settings(refresh=False)
            opps = scan_opportunities(settings)
            db = get_database()
            persist_scan_snapshot(db.paper_engine, opps, mode="paper")
            log.info("scheduler: persisted snapshot of %d opportunities", len(opps))
        except Exception as exc:  # noqa: BLE001
            log.warning("scheduler scan failed: %s", exc)

    scheduler = BackgroundScheduler(daemon=True)
    # Every 10 minutes — cheap, public-data only.
    scheduler.add_job(_job, "interval", minutes=10, id="scan_snapshot", max_instances=1)
    scheduler.start()
    log.info("scheduler started (scan_snapshot every 10 minutes)")
    return scheduler


def main() -> int:
    """Process entry point."""
    configure_logging(level=os.environ.get("LOG_LEVEL", "INFO"))
    log.info("=== PolyLiquidBot starting ===")
    _force_safe_startup()

    settings = get_settings(refresh=True)
    log.info("trading_mode=%s safe_default=%s", settings.trading_mode, settings.is_safe_default())

    # Databases (creates schema if needed).
    get_database(refresh=True)

    # API server (best-effort; not required for Telegram).
    try:
        _start_api_server(port=int(os.environ.get("API_PORT", "8080")))
    except Exception as exc:  # noqa: BLE001
        log.warning("could not start API server: %s", exc)

    # Scheduler.
    try:
        _start_scheduler()
    except Exception as exc:  # noqa: BLE001
        log.warning("could not start scheduler: %s", exc)

    # Telegram (blocks). This is required.
    if not settings.get_telegram_token():
        log.error(
            "TELEGRAM_BOT_TOKEN is not set. PolyLiquidBot requires Telegram as "
            "its control panel. Exiting."
        )
        return 2

    # Handle SIGTERM/SIGINT cleanly inside docker.
    def _shutdown(signum, frame):  # noqa: ANN001
        log.warning("received signal %s, disarming and shutting down", signum)
        disarm()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    from .monitoring.telegram import run_polling

    try:
        run_polling(settings)
    except Exception as exc:  # noqa: BLE001
        log.exception("telegram polling crashed: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
