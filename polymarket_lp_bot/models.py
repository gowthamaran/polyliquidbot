"""Plain dataclass models shared across the bot.

These are deliberately framework-free (no ORM here) so they can be used by
scanners, strategy, paper engine, and API layers interchangeably.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class TradingMode(str, Enum):
    PAPER = "paper"
    LIVE = "live"


class ApprovalStatus(str, Enum):
    """Lifecycle of a mainnet approval row."""

    QUALITY_PREVIEW_READY = "quality_preview_ready"
    ARMED = "armed"
    APPROVED = "approved"
    REJECTED = "rejected"
    DISARMED = "disarmed"
    ERROR = "error"


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Raw market data (from Gamma / CLOB)
# ---------------------------------------------------------------------------
@dataclass
class MarketOutcome:
    """A single outcome token of a binary Polymarket market."""

    token_id: str
    outcome: str
    price: Optional[float] = None  # last / midpoint price 0..1


@dataclass
class Market:
    """A normalized active Polymarket market."""

    condition_id: str
    question: str
    slug: Optional[str] = None
    active: bool = True
    closed: bool = False
    outcomes: list[MarketOutcome] = field(default_factory=list)
    liquidity: Optional[float] = None
    volume: Optional[float] = None
    volume24h: Optional[float] = None
    end_date: Optional[str] = None
    description: Optional[str] = None
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Orderbook math
# ---------------------------------------------------------------------------
@dataclass
class OrderbookSnapshot:
    """Aggregated best-bid / best-ask / depth view of a token's book."""

    token_id: str
    best_bid: Optional[float]
    best_ask: Optional[float]
    midpoint: Optional[float]
    spread: Optional[float]
    spread_pct: Optional[float]
    bid_depth: float  # shares available within depth window
    ask_depth: float
    est_fill_price: Optional[float]  # estimated price to take the chosen side
    bid_depth_usdc: float
    ask_depth_usdc: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Rewards (LP liquidity mining)
# ---------------------------------------------------------------------------
@dataclass
class RewardInfo:
    """Parsed liquidity-mining reward for a token / market."""

    token_id: str
    daily_reward_usdc: float
    expected_reward_usdc: Optional[float] = None  # per order, per day
    daily_yield_pct: Optional[float] = None
    source: str = "data-api"
    suspicious: bool = False
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Strategy output
# ---------------------------------------------------------------------------
@dataclass
class Opportunity:
    """A scored, risk-checked opportunity ready for allocation / content."""

    condition_id: str
    token_id: str
    question: str
    side: Side
    price: float
    spread: float
    spread_pct: float
    depth_usdc: float
    daily_reward_usdc: float
    daily_yield_pct: float
    risk_score: float  # 0 (safe) .. 1 (very risky)
    opportunity_score: float  # 1..10
    suggested_size_usdc: float
    reason: str
    reward_suspicious: bool = False
    topic_risky: bool = False
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def acceptable(self) -> bool:
        return self.opportunity_score >= 7.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["side"] = self.side.value
        return d


# ---------------------------------------------------------------------------
# Paper trading
# ---------------------------------------------------------------------------
@dataclass
class PaperOrder:
    condition_id: str
    token_id: str
    question: str
    side: Side
    price: float
    shares: float
    notional_usdc: float
    reward_est_daily_usdc: float
    score: float
    created_at: str = field(default_factory=utcnow_iso)
    status: str = "open"  # open | closed
    closed_at: Optional[str] = None
    close_price: Optional[float] = None
    realized_pnl: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["side"] = self.side.value
        return d


# ---------------------------------------------------------------------------
# Mainnet approvals
# ---------------------------------------------------------------------------
@dataclass
class MainnetApproval:
    id: int
    created_at: str
    status: str
    market_title: str
    token_id: str
    side: str
    price: float
    size_shares: float
    max_order_usdc: float
    preview_text: str
    result: str = "no_order_placed"
    error_message: Optional[str] = None
    order_response: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Content
# ---------------------------------------------------------------------------
@dataclass
class ContentDraft:
    market_title: str
    spread: Optional[float]
    reward_per_day: Optional[float]
    daily_yield_pct: Optional[float]
    body: str
    score: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
