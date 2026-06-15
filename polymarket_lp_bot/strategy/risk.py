"""Risk filtering: topic / keyword risk + general quality gates.

This module never *blocks* paper analysis (paper is always allowed to surface
opportunities so the user can learn), but it marks opportunities so the
mainnet approval flow can refuse risky ones.

The hard enforcement lives in :mod:`polymarket_lp_bot.execution.approvals`.
"""

from __future__ import annotations

from typing import Iterable

from ..config import Settings, get_settings
from ..logging_utils import get_logger
from ..models import Market, Opportunity, RewardInfo

log = get_logger(__name__)


def topic_risk_score(question: str, settings: Settings | None = None) -> tuple[float, list[str]]:
    """Return ``(risk_score, matched_keywords)`` for a market title.

    risk_score is 0.0 (safe) .. 1.0 (blocked topic). Any keyword hit ⇒ 1.0.
    """
    settings = settings or get_settings()
    if not settings.mainnet_block_topic_risk:
        return 0.0, []
    text = (question or "").lower()
    hits = [kw for kw in settings.blocked_keywords if kw and kw in text]
    return (1.0 if hits else 0.0), hits


def is_topic_risky(question: str, settings: Settings | None = None) -> bool:
    score, _ = topic_risk_score(question, settings)
    return score >= 1.0


def reward_blocked_for_mainnet(reward: RewardInfo, settings: Settings | None = None) -> bool:
    """True if a reward looks fake and must not back a mainnet order."""
    settings = settings or get_settings()
    if not settings.mainnet_block_suspicious_reward:
        return False
    return bool(reward.suspicious)


def reward_below_floor(reward: RewardInfo, settings: Settings | None = None) -> bool:
    """True if the reward is positive but below the minimum credible floor."""
    settings = settings or get_settings()
    return 0.0 < reward.daily_reward_usdc < settings.mainnet_min_expected_reward_usdc


def market_quality_issues(market: Market) -> list[str]:
    """Return a list of data-quality issues for a market (empty = clean)."""
    issues: list[str] = []
    if not market.condition_id:
        issues.append("missing condition_id")
    if not market.outcomes:
        issues.append("no outcome tokens")
    if market.liquidity is not None and market.liquidity <= 0:
        issues.append("zero liquidity")
    return issues


def passes_mainnet_gates(
    opp: Opportunity,
    settings: Settings | None = None,
) -> tuple[bool, str]:
    """Strict gate used by the mainnet approval flow.

    Returns ``(ok, reason)``. ``ok=False`` ⇒ the order must be refused.
    """
    settings = settings or get_settings()
    if opp.topic_risky:
        return False, "topic_risky"
    if opp.reward_suspicious:
        return False, "reward_suspicious"
    if opp.daily_reward_usdc > 0 and opp.daily_reward_usdc < settings.mainnet_min_expected_reward_usdc:
        return False, "reward_below_floor"
    if not (0.0 < opp.price < 1.0):
        return False, "invalid_price"
    if opp.daily_yield_pct > settings.mainnet_max_expected_daily_pct and opp.daily_reward_usdc > 0:
        return False, "yield_too_high"
    return True, "ok"


def filter_clean(opps: Iterable[Opportunity]) -> list[Opportunity]:
    """Keep only opportunities with acceptable score and clean data."""
    return [o for o in opps if o.acceptable and 0.0 < o.price < 1.0]
