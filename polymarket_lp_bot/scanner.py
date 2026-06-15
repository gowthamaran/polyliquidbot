"""High-level scanner that orchestrates Gamma + CLOB + rewards + scoring.

Public entry point: :func:`scan_opportunities`. Returns a ranked list of
:class:`Opportunity` objects. This module performs **no** persistence and
**no** execution — it is pure analysis.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import text
from sqlalchemy.engine import Engine

from .config import Settings, get_settings
from .logging_utils import get_logger
from .models import Market, Opportunity
from .polymarket.clob import ClobPublicClient
from .polymarket.gamma import GammaClient
from .polymarket.orderbook import build_snapshot
from .polymarket.rewards import RewardClient
from .strategy.risk import market_quality_issues
from .strategy.scorer import score_opportunity

log = get_logger(__name__)


class Scanner:
    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self.gamma = GammaClient(self.settings)
        self.clob = ClobPublicClient(self.settings)
        self.rewards = RewardClient(self.settings)

    def scan(self, limit: int = 0, top_n: int = 0) -> List[Opportunity]:
        """Run a full scan and return ranked opportunities.

        Args:
            limit: max markets to pull from Gamma (0 → settings default).
            top_n: return at most this many (0 → settings default).
        """
        limit = limit or self.settings.scan_markets_limit
        top_n = top_n or self.settings.scan_top_n

        markets = self.gamma.fetch_active_markets(limit=limit)
        log.info("scan: %d markets from gamma", len(markets))

        opportunities: List[Opportunity] = []
        for market in markets:
            try:
                opp = self._score_market(market)
            except Exception as exc:  # noqa: BLE001  — never let one market abort scan
                log.debug("scan: skip market %s (%s)", market.condition_id, exc)
                continue
            if opp is not None:
                opportunities.append(opp)

        # Rank: score desc, then tighter spread, then more depth.
        opportunities.sort(
            key=lambda o: (o.opportunity_score, -o.spread_pct, o.depth_usdc),
            reverse=True,
        )
        top = opportunities[:top_n]
        log.info("scan: %d opportunities (%d top)", len(opportunities), len(top))
        return top

    # ------------------------------------------------------------------
    def _score_market(self, market: Market) -> Optional[Opportunity]:
        issues = market_quality_issues(market)
        if issues:
            log.debug("scan: reject %s — %s", market.condition_id, "; ".join(issues))
            return None

        # Score the *better* of the two outcome tokens (tighter book).
        best: Optional[Opportunity] = None
        for outcome in market.outcomes:
            if not outcome.token_id:
                continue
            try:
                snap = self._snapshot_for(outcome.token_id)
            except Exception as exc:  # noqa: BLE001
                log.debug("scan: book fetch failed %s: %s", outcome.token_id, exc)
                continue
            if snap is None or snap.midpoint is None:
                continue
            if snap.spread is None or snap.spread <= 0:
                continue
            try:
                reward = self.rewards.fetch_token_reward(outcome.token_id)
            except Exception as exc:  # noqa: BLE001
                log.debug("scan: reward fetch failed %s: %s", outcome.token_id, exc)
                continue
            opp = score_opportunity(market, snap, reward, self.settings)
            if best is None or opp.opportunity_score > best.opportunity_score:
                best = opp
        return best

    def _snapshot_for(self, token_id: str):
        book = self.clob.get_book(token_id)
        if not book:
            return None
        best_bid = self.clob.get_price(token_id, "BUY")
        best_ask = self.clob.get_price(token_id, "SELL")
        mid = self.clob.get_midpoint(token_id)
        return build_snapshot(
            token_id=token_id,
            book=book,
            best_bid=best_bid,
            best_ask=best_ask,
            midpoint_hint=mid,
            sample_order_usdc=self.settings.max_order_usdc,
        )


# ---------------------------------------------------------------------------
def scan_opportunities(settings: Optional[Settings] = None, top_n: int = 0) -> List[Opportunity]:
    """Module-level convenience wrapper used by commands/scheduler/API."""
    return Scanner(settings).scan(top_n=top_n)


def persist_scan_snapshot(engine: Engine, opps: List[Opportunity], mode: str = "paper") -> None:
    """Persist a compact JSON snapshot of the latest scan for the API."""
    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    top_json = json.dumps([o.to_dict() for o in opps[:20]], default=str)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO scan_snapshots
                  (created_at, mode, markets_scanned, opportunities_count, top_json)
                VALUES (:ts, :mode, :scanned, :cnt, :js)
                """
            ),
            {
                "ts": created_at,
                "mode": mode,
                "scanned": len(opps),
                "cnt": len(opps),
                "js": top_json,
            },
        )


def best_safe_opportunity(
    opps: List[Opportunity], settings: Optional[Settings] = None
) -> Optional[Opportunity]:
    """Return the best opportunity that passes mainnet gates (or None)."""
    from .strategy.risk import passes_mainnet_gates

    settings = settings or get_settings()
    for opp in sorted(opps, key=lambda o: o.opportunity_score, reverse=True):
        ok, _ = passes_mainnet_gates(opp, settings)
        if ok:
            return opp
    return None
