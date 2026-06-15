"""Opportunity scoring.

The score is a deterministic 1..10 number combining:

  * spread tightness           (tighter ⇒ higher)
  * reward/day sanity          (real, non-suspicious ⇒ higher)
  * liquidity depth near mid   (deeper ⇒ higher)
  * market quality             (volume, not about to close)
  * topic risk                 (risky ⇒ capped low)

Anything < 7 is considered a reject for execution (still surfaced for content).
"""

from __future__ import annotations

from typing import Optional

from ..config import Settings, get_settings
from ..models import (
    Market,
    Opportunity,
    OrderbookSnapshot,
    RewardInfo,
    Side,
)
from .risk import topic_risk_score


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _safe_div(a: Optional[float], b: Optional[float]) -> float:
    if a is None or b is None or b == 0:
        return 0.0
    return a / b


def score_opportunity(
    market: Market,
    snap: OrderbookSnapshot,
    reward: RewardInfo,
    settings: Optional[Settings] = None,
) -> Opportunity:
    """Produce a fully-scored :class:`Opportunity` for one token.

    Always returns an Opportunity (never raises on bad data — it encodes the
    failure in the score/reason so callers can decide). Side selection prefers
    BUY on the cheaper outcome token to capture spread as a maker.
    """
    settings = settings or get_settings()

    token_id = snap.token_id
    question = market.question
    midpoint = snap.midpoint
    spread = snap.spread
    spread_pct = snap.spread_pct
    depth_usdc = max(snap.bid_depth_usdc, snap.ask_depth_usdc)

    # Default risk/topic flags.
    topic_score, hits = topic_risk_score(question, settings)
    topic_risky = topic_score >= 1.0
    reward_suspicious = bool(reward.suspicious)

    # --- choose side + price ----------------------------------------------
    # A maker BUY at best bid captures the bid side of the spread.
    price = snap.best_bid if snap.best_bid is not None else midpoint
    side = Side.BUY

    # --- component sub-scores (0..1) --------------------------------------
    # Spread tightness: <=0.5% excellent, >=5% poor.
    sp = spread_pct if spread_pct is not None else None
    if sp is None:
        spread_score = 0.0
    else:
        spread_score = _clamp((0.05 - sp) / (0.05 - 0.005))

    # Reward sanity: real reward in a sane band boosts the score; suspicious or
    # too-low reward caps it. We never reward fake values.
    if reward_suspicious or reward.daily_reward_usdc <= 0:
        reward_score = 0.0
    elif reward.daily_reward_usdc < settings.mainnet_min_expected_reward_usdc:
        reward_score = 0.15
    else:
        # Saturate at the configured reward cap.
        reward_score = _clamp(
            reward.daily_reward_usdc / settings.mainnet_max_expected_reward_usdc
        )

    # Liquidity depth: >= $5k near mid excellent, <$100 poor.
    depth_score = _clamp(depth_usdc / 5000.0)

    # Market quality: 24h volume proxy.
    vol24 = market.volume24h or 0.0
    quality_score = _clamp(vol24 / 50000.0)

    # Price centrality: avoid extreme 0.02 / 0.98 markets (low two-way flow).
    if midpoint is None or not (0 < midpoint < 1):
        centrality_score = 0.0
    else:
        # Distance from 0.5, scaled.
        centrality_score = _clamp(1.0 - abs(midpoint - 0.5) / 0.5)

    # --- weighted blend -> 1..10 ------------------------------------------
    base = (
        0.30 * spread_score
        + 0.22 * reward_score
        + 0.20 * depth_score
        + 0.13 * quality_score
        + 0.15 * centrality_score
    )

    # Hard caps for risky topic / suspicious reward.
    if topic_risky:
        base = min(base, 0.45)  # at most ~4.5
    if reward_suspicious:
        base = min(base, 0.45)

    score = round(max(1.0, min(10.0, base * 10.0)), 2)

    # Daily yield estimate relative to chosen maker price.
    daily_yield_pct = 0.0
    if price and price > 0 and reward.daily_reward_usdc > 0:
        # Yield = daily reward / (price * shares) for a $1-share stake basis.
        daily_yield_pct = (reward.daily_reward_usdc / max(price, 0.01)) * 100.0
        daily_yield_pct = round(daily_yield_pct, 3)

    reason_bits: list[str] = []
    if spread_score >= 0.6:
        reason_bits.append("tight spread")
    if reward_score >= 0.4:
        reason_bits.append("sane reward")
    if depth_score >= 0.4:
        reason_bits.append("decent liquidity")
    if centrality_score >= 0.6:
        reason_bits.append("balanced price")
    if topic_risky:
        reason_bits.append(f"risky topic ({','.join(hits[:3])})")
    if reward_suspicious:
        reason_bits.append(f"suspicious reward ({reward.reason})")
    if not reason_bits:
        reason_bits.append("weak signal")

    opp = Opportunity(
        condition_id=market.condition_id,
        token_id=token_id,
        question=question,
        side=side,
        price=float(price) if price is not None else 0.0,
        spread=float(spread) if spread is not None else 0.0,
        spread_pct=float(spread_pct) if spread_pct is not None else 0.0,
        depth_usdc=float(depth_usdc),
        daily_reward_usdc=float(reward.daily_reward_usdc),
        daily_yield_pct=float(daily_yield_pct),
        risk_score=float(topic_score),
        opportunity_score=float(score),
        suggested_size_usdc=0.0,  # filled by allocator
        reason="; ".join(reason_bits),
        reward_suspicious=reward_suspicious,
        topic_risky=topic_risky,
        raw={
            "liquidity": market.liquidity,
            "volume24h": market.volume24h,
            "best_bid": snap.best_bid,
            "best_ask": snap.best_ask,
            "midpoint": snap.midpoint,
            "slug": market.slug,
            "reward_source": reward.source,
        },
    )
    return opp
