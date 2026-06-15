"""SQLite engine factories and lightweight helpers.

Two independent databases are used:
  * ``paper_pnl.sqlite``      — paper trading state (orders + PnL + snapshots)
  * ``mainnet_approvals.sqlite`` — mainnet approval ledger (high-trust)

Keeping them separate means an accidental wipe of paper data can never touch
the mainnet approval ledger.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from ..config import Settings, get_settings
from ..logging_utils import get_logger
from .schema import init_schema

log = get_logger(__name__)


def _sqlite_url(path: Path) -> str:
    # Three slashes = relative, four = absolute. Use absolute to be safe.
    return f"sqlite:///{path.resolve().as_posix()}"


def make_engine(path: Path) -> Engine:
    """Create a SQLite engine with sensible, concurrency-friendly defaults."""
    path.parent.mkdir(parents=True, exist_ok=True)
    url = _sqlite_url(path)
    engine = create_engine(
        url,
        # SQLite has no real connection pool; a single connection with
        # check_same_thread=False lets background threads share it.
        connect_args={"check_same_thread": False},
        pool_pre_ping=True,
        future=True,
    )
    # Recommended SQLite pragmas for write safety.
    with engine.begin() as conn:
        conn.execute(text("PRAGMA journal_mode=WAL;"))
        conn.execute(text("PRAGMA synchronous=NORMAL;"))
        conn.execute(text("PRAGMA foreign_keys=ON;"))
    return engine


class Database:
    """Holds both engines and ensures schemas exist."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self.paper_engine: Engine = make_engine(self.settings.paper_db_path_resolved)
        self.approval_engine: Engine = make_engine(self.settings.approval_db_path_resolved)
        init_schema(self.paper_engine)
        init_schema(self.approval_engine)
        log.info(
            "databases ready (paper=%s approvals=%s)",
            self.settings.paper_db_path,
            self.settings.approval_db_path,
        )


# Module-level singleton (lazy), so handlers/scheduler share one connection set.
_db: Optional[Database] = None


def get_database(refresh: bool = False) -> Database:
    global _db
    if refresh or _db is None:
        _db = Database()
    return _db
