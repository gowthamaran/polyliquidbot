"""Orderbook math: turn raw CLOB book dicts into a clean snapshot.

A book looks like::

    {
      "bids": [{"price": "0.49", "size": "120"}, ...],   # descending price
      "asks": [{"price": "0.51", "size": "80"},  ...],    # ascending price
    }

We compute spread, midpoint, depth near midpoint, and an estimated fill price
for a small maker/taker order.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from ..logging_utils import get_logger
from ..models import OrderbookSnapshot

log = get_logger(__name__)

# Fraction of price (e.g. 1%) within which we count "depth near midpoint".
DEFAULT_DEPTH_BAND_PCT = 0.01


@dataclass
class _Level:
    price: float
    size: float


def parse_levels(raw: List[Dict[str, Any]]) -> List[_Level]:
    """Parse [{"price":"0.5","size":"100"}, ...] into floats."""
    out: List[_Level] = []
    if not isinstance(raw, list):
        return out
    for lvl in raw:
        if not isinstance(lvl, dict):
            continue
        try:
            p = float(lvl.get("price"))
            s = float(lvl.get("size"))
        except (TypeError, ValueError):
            continue
        if not (p == p) or not (s == s):
            continue
        if p <= 0 or p >= 1 or s <= 0:
            continue
        out.append(_Level(price=p, size=s))
    return out


def build_snapshot(
    token_id: str,
    book: Dict[str, Any],
    best_bid: Optional[float] = None,
    best_ask: Optional[float] = None,
    midpoint_hint: Optional[float] = None,
    depth_band_pct: float = DEFAULT_DEPTH_BAND_PCT,
    sample_order_usdc: float = 5.0,
) -> OrderbookSnapshot:
    """Build an :class:`OrderbookSnapshot` from a raw book dict.

    ``sample_order_usdc`` is used to estimate a fill price: we walk the book
    spending that many dollars, and report the volume-weighted average price.
    """
    bids = parse_levels(book.get("bids")) if isinstance(book, dict) else []
    asks = parse_levels(book.get("asks")) if isinstance(book, dict) else []
    bids.sort(key=lambda lv: lv.price, reverse=True)  # best bid first
    asks.sort(key=lambda lv: lv.price)  # best ask first

    best_bid = best_bid if best_bid is not None else (bids[0].price if bids else None)
    best_ask = best_ask if best_ask is not None else (asks[0].price if asks else None)

    midpoint = midpoint_hint
    if midpoint is None and best_bid is not None and best_ask is not None:
        midpoint = (best_bid + best_ask) / 2.0
    elif midpoint is None and best_bid is not None:
        midpoint = best_bid
    elif midpoint is None and best_ask is not None:
        midpoint = best_ask

    spread: Optional[float] = None
    spread_pct: Optional[float] = None
    if best_bid is not None and best_ask is not None and best_ask >= best_bid:
        spread = best_ask - best_bid
        if midpoint and midpoint > 0:
            spread_pct = spread / midpoint

    # Depth near midpoint within depth_band_pct, in shares and USDC.
    bid_depth_sh, bid_depth_usd = _depth(bids, midpoint, depth_band_pct, side="bid")
    ask_depth_sh, ask_depth_usd = _depth(asks, midpoint, depth_band_pct, side="ask")

    # Estimated fill price for a small BUY (walk asks) — used for sanity display.
    est_fill_price = _vwap_walk(asks, sample_order_usdc)

    return OrderbookSnapshot(
        token_id=token_id,
        best_bid=best_bid,
        best_ask=best_ask,
        midpoint=midpoint,
        spread=spread,
        spread_pct=spread_pct,
        bid_depth=bid_depth_sh,
        ask_depth=ask_depth_sh,
        est_fill_price=est_fill_price,
        bid_depth_usdc=bid_depth_usd,
        ask_depth_usdc=ask_depth_usd,
    )


def _depth(
    levels: List[_Level],
    midpoint: Optional[float],
    band_pct: float,
    side: str,
) -> tuple[float, float]:
    """Sum shares/USDC within ±band_pct of midpoint."""
    if not levels or midpoint is None or midpoint <= 0:
        return 0.0, 0.0
    lo = midpoint * (1 - band_pct)
    hi = midpoint * (1 + band_pct)
    shares = 0.0
    usd = 0.0
    for lv in levels:
        if lo <= lv.price <= hi:
            shares += lv.size
            usd += lv.size * lv.price
    return shares, usd


def _vwap_walk(levels: List[_Level], budget_usdc: float) -> Optional[float]:
    """Walk levels spending ``budget_usdc``; return volume-weighted avg price."""
    if not levels or budget_usdc <= 0:
        return None
    remaining = budget_usdc
    total_shares = 0.0
    total_usd = 0.0
    for lv in levels:
        if remaining <= 1e-9:
            break
        cost_full = lv.price * lv.size
        if cost_full <= remaining:
            take_usd = cost_full
            take_sh = lv.size
        else:
            take_sh = remaining / lv.price
            take_usd = remaining
        total_shares += take_sh
        total_usd += take_usd
        remaining -= take_usd
    if total_shares <= 0:
        return None
    return total_usd / total_shares
