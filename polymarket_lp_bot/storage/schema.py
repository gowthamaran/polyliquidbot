"""SQLite schema definitions.

We use raw DDL (executed via ``sqlalchemy.text``) to keep the schema explicit,
versioned, and easy to inspect with the ``sqlite3`` CLI. Each ``CREATE TABLE``
is ``IF NOT EXISTS`` so the bot is safe to (re)start at any time.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Engine

from ..logging_utils import get_logger

log = get_logger(__name__)

# ---------------------------------------------------------------------------
# DDL
# ---------------------------------------------------------------------------
PAPER_ORDERS_DDL = """
CREATE TABLE IF NOT EXISTS paper_orders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL,
  condition_id TEXT NOT NULL,
  token_id TEXT NOT NULL,
  question TEXT NOT NULL,
  side TEXT NOT NULL,
  price REAL NOT NULL,
  shares REAL NOT NULL,
  notional_usdc REAL NOT NULL,
  reward_est_daily_usdc REAL NOT NULL,
  score REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'open',
  closed_at TEXT,
  close_price REAL,
  realized_pnl REAL
);
"""

PAPER_PNL_DDL = """
CREATE TABLE IF NOT EXISTS paper_pnl (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  recorded_at TEXT NOT NULL,
  total_exposure_usdc REAL NOT NULL,
  unrealized_usdc REAL NOT NULL,
  realized_usdc REAL NOT NULL,
  reward_accrued_usdc REAL NOT NULL DEFAULT 0,
  note TEXT
);
"""

MAINNET_APPROVALS_DDL = """
CREATE TABLE IF NOT EXISTS mainnet_approvals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL,
  status TEXT NOT NULL,
  market_title TEXT NOT NULL,
  token_id TEXT NOT NULL,
  side TEXT NOT NULL,
  price REAL NOT NULL,
  size_shares REAL NOT NULL,
  max_order_usdc REAL NOT NULL,
  preview_text TEXT NOT NULL,
  result TEXT DEFAULT 'no_order_placed',
  error_message TEXT,
  order_response TEXT
);
"""

CONTENT_DRAFTS_DDL = """
CREATE TABLE IF NOT EXISTS content_drafts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL,
  market_title TEXT NOT NULL,
  token_id TEXT,
  body TEXT NOT NULL,
  score REAL,
  mode TEXT NOT NULL DEFAULT 'draft',
  published INTEGER NOT NULL DEFAULT 0
);
"""

SCAN_SNAPSHOTS_DDL = """
CREATE TABLE IF NOT EXISTS scan_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL,
  mode TEXT NOT NULL,
  markets_scanned INTEGER NOT NULL,
  opportunities_count INTEGER NOT NULL,
  top_json TEXT NOT NULL
);
"""

# Helpful indexes (idempotent).
_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_paper_orders_status ON paper_orders(status);",
    "CREATE INDEX IF NOT EXISTS idx_paper_orders_token ON paper_orders(token_id);",
    "CREATE INDEX IF NOT EXISTS idx_mainnet_approvals_status ON mainnet_approvals(status);",
    "CREATE INDEX IF NOT EXISTS idx_mainnet_approvals_token ON mainnet_approvals(token_id);",
    "CREATE INDEX IF NOT EXISTS idx_scan_snapshots_created ON scan_snapshots(created_at);",
    "CREATE INDEX IF NOT EXISTS idx_content_drafts_created ON content_drafts(created_at);",
]

ALL_DDL = [
    PAPER_ORDERS_DDL,
    PAPER_PNL_DDL,
    MAINNET_APPROVALS_DDL,
    CONTENT_DRAFTS_DDL,
    SCAN_SNAPSHOTS_DDL,
]


def init_schema(engine: Engine) -> None:
    """Create all tables/indexes if they do not already exist."""
    with engine.begin() as conn:
        for ddl in ALL_DDL:
            conn.execute(text(ddl))
        for idx in _INDEXES:
            conn.execute(text(idx))
    log.info("schema initialised on %s", engine.url)
