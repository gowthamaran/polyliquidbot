"""Position sizing / allocation.

Rules (from the spec):
  * Total paper capital cap: ``MAX_TOTAL_CAPITAL_USDC``
  * Per-order paper caps by score:
        score 10 → up to $12
        score 9  → ~$9.67
        score 8  → ~$7.33
        score 7  → ~$5
        below 7  → reject (0)
  * For mainnet, always cap to ``MAX_ORDER_USDC`` (default $5), and never
    exceed remaining total capital.
  * Sizes are rounded safely (2 decimals) and never negative.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

from ..config import Settings, get_settings
from ..models import Opportunity


@dataclass
class AllocationResult:
    ok: bool
    size_usdc: float
    shares: float
    price: float
    reason: str


# Paper size ladder keyed by integer score bucket.
_PAPER_SIZE_BY_SCORE = {
    10: 12.0,
    9: 9.67,
    8: 7.33,
    7: 5.0,
}


def paper_size_for_score(score: float, settings: Optional[Settings] = None) -> float:
    """Return the paper-mode target size for a given score, or 0 if rejected."""
    settings = settings or get_settings()
    if score < 7.0:
        return 0.0
    bucket = int(round(score))
    # Clamp bucket into [7,10].
    bucket = max(7, min(10, bucket))
    base = _PAPER_SIZE_BY_SCORE[bucket]
    # Never exceed the configured per-order cap, even in paper mode.
    return round(min(base, settings.max_order_usdc if settings.max_order_usdc else base), 2)


def allocate_paper(
    opp: Opportunity,
    remaining_capital_usdc: float,
    settings: Optional[Settings] = None,
) -> AllocationResult:
    """Size a paper order, respecting remaining capital and score ladder."""
    settings = settings or get_settings()

    if opp.opportunity_score < 7.0:
        return AllocationResult(False, 0.0, 0.0, opp.price, "score below 7, reject")
    if not (0.0 < opp.price < 1.0):
        return AllocationResult(False, 0.0, 0.0, opp.price, "invalid price")
    if remaining_capital_usdc < settings.min_order_usdc:
        return AllocationResult(False, 0.0, 0.0, opp.price, "insufficient remaining capital")

    target = paper_size_for_score(opp.opportunity_score, settings)
    # Clamp to remaining capital + per-order cap.
    max_allowed = min(settings.max_order_usdc, remaining_capital_usdc)
    size = min(target, max_allowed)
    size = round(size, 2)
    if size < settings.min_order_usdc:
        return AllocationResult(False, 0.0, 0.0, opp.price, "size below minimum")

    shares = round(size / opp.price, 4) if opp.price > 0 else 0.0
    return AllocationResult(True, size, shares, opp.price, f"paper size for score {opp.opportunity_score:.1f}")


def allocate_mainnet(
    opp: Opportunity,
    remaining_capital_usdc: float,
    settings: Optional[Settings] = None,
) -> AllocationResult:
    """Size a *mainnet* order — always capped to MAX_ORDER_USDC.

    The output is intentionally tiny. We round shares to a safe precision and
    refuse anything that would breach the per-order cap or total cap.
    """
    settings = settings or get_settings()

    if not (0.0 < opp.price < 1.0):
        return AllocationResult(False, 0.0, 0.0, opp.price, "invalid price")
    if opp.opportunity_score < 7.0:
        return AllocationResult(False, 0.0, 0.0, opp.price, "score below 7")
    if remaining_capital_usdc < settings.min_order_usdc:
        return AllocationResult(False, 0.0, 0.0, opp.price, "insufficient remaining capital")

    target = min(settings.max_order_usdc, remaining_capital_usdc)
    # For mainnet we start from the per-order cap (default $5) regardless of
    # the higher paper ladder — real money stays small.
    size = round(min(target, settings.max_order_usdc), 2)
    if size < settings.min_order_usdc:
        return AllocationResult(False, 0.0, 0.0, opp.price, "size below minimum")

    shares = round(size / opp.price, 4) if opp.price > 0 else 0.0
    return AllocationResult(
        ok=True,
        size_usdc=size,
        shares=shares,
        price=opp.price,
        reason=f"mainnet size capped at {settings.max_order_usdc} USDC",
    )


def rank_and_allocate_paper(
    opps: List[Opportunity],
    total_capital: float,
    settings: Optional[Settings] = None,
) -> List[tuple[Opportunity, AllocationResult]]:
    """Greedy allocate paper capital across ranked opportunities.

    Highest score first; stop when capital is exhausted or min order breached.
    """
    settings = settings or get_settings()
    ranked = sorted(
        [o for o in opps if o.acceptable],
        key=lambda o: (o.opportunity_score, -o.spread_pct),
        reverse=True,
    )
    out: list[tuple[Opportunity, AllocationResult]] = []
    remaining = total_capital
    for opp in ranked:
        res = allocate_paper(opp, remaining, settings)
        if res.ok:
            out.append((opp, res))
            remaining = round(remaining - res.size_usdc, 2)
        if remaining < settings.min_order_usdc:
            break
    return out
