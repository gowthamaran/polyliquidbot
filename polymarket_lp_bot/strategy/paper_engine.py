"""Paper trading engine: persist paper orders and compute PnL.

All persistence goes to the *paper* SQLite database. Nothing here can touch
the mainnet approval ledger or place real orders.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import text
from sqlalchemy.engine import Engine

from ..logging_utils import get_logger
from ..models import Opportunity, PaperOrder, Side
from .allocator import AllocationResult, allocate_paper, rank_and_allocate_paper

log = get_logger(__name__)


class PaperEngine:
    def __init__(self, engine: Engine, total_capital: float) -> None:
        self.engine = engine
        self.total_capital = float(total_capital)

    # ------------------------------------------------------------------
    # Capital accounting
    # ------------------------------------------------------------------
    def open_exposure_usdc(self) -> float:
        """Sum of notional for currently open paper orders."""
        with self.engine.begin() as conn:
            row = conn.execute(
                text("SELECT COALESCE(SUM(notional_usdc),0) FROM paper_orders WHERE status='open'")
            ).fetchone()
        return float(row[0]) if row and row[0] is not None else 0.0

    def remaining_capital(self) -> float:
        return round(max(0.0, self.total_capital - self.open_exposure_usdc()), 2)

    # ------------------------------------------------------------------
    # Order lifecycle
    # ------------------------------------------------------------------
    def place(self, opp: Opportunity, alloc: AllocationResult) -> PaperOrder:
        """Persist a single paper order from an allocation result."""
        order = PaperOrder(
            condition_id=opp.condition_id,
            token_id=opp.token_id,
            question=opp.question,
            side=Side(opp.side) if isinstance(opp.side, str) else opp.side,
            price=alloc.price,
            shares=alloc.shares,
            notional_usdc=alloc.size_usdc,
            reward_est_daily_usdc=opp.daily_reward_usdc,
            score=opp.opportunity_score,
        )
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO paper_orders
                      (created_at, condition_id, token_id, question, side, price,
                       shares, notional_usdc, reward_est_daily_usdc, score, status)
                    VALUES
                      (:created_at, :condition_id, :token_id, :question, :side, :price,
                       :shares, :notional_usdc, :reward_est_daily_usdc, :score, 'open')
                    """
                ),
                {
                    "created_at": order.created_at,
                    "condition_id": order.condition_id,
                    "token_id": order.token_id,
                    "question": order.question,
                    "side": order.side.value,
                    "price": order.price,
                    "shares": order.shares,
                    "notional_usdc": order.notional_usdc,
                    "reward_est_daily_usdc": order.reward_est_daily_usdc,
                    "score": order.score,
                },
            )
        log.info(
            "paper order placed: %s %s @ %.4f x%.2f sh ($%.2f) score=%.1f",
            order.side.value,
            order.token_id,
            order.price,
            order.shares,
            order.notional_usdc,
            order.score,
        )
        return order

    def place_best(self, opps: List[Opportunity]) -> Optional[tuple[Opportunity, AllocationResult, PaperOrder]]:
        """Pick + allocate + persist the single best paper opportunity."""
        ranked = rank_and_allocate_paper(opps, self.total_capital)
        if not ranked:
            log.info("no acceptable paper opportunities to trade")
            return None
        # rank_and_allocate_paper already consumed remaining capital; for a
        # single best we re-evaluate against current open exposure.
        remaining = self.remaining_capital()
        for opp, _ in ranked:
            alloc = allocate_paper(opp, remaining)
            if alloc.ok:
                order = self.place(opp, alloc)
                return opp, alloc, order
        return None

    def list_open(self, limit: int = 25) -> List[PaperOrder]:
        with self.engine.connect() as conn:
            rows = conn.execute(
                text(
                    """
                    SELECT created_at, condition_id, token_id, question, side, price,
                           shares, notional_usdc, reward_est_daily_usdc, score
                    FROM paper_orders WHERE status='open'
                    ORDER BY created_at DESC LIMIT :lim
                    """
                ),
                {"lim": limit},
            ).fetchall()
        return [
            PaperOrder(
                condition_id=r[1], token_id=r[2], question=r[3],
                side=Side(r[4]), price=float(r[5]), shares=float(r[6]),
                notional_usdc=float(r[7]), reward_est_daily_usdc=float(r[8]),
                score=float(r[9]), created_at=r[0],
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # PnL
    # ------------------------------------------------------------------
    def pnl_summary(
        self, mark_provider=None
    ) -> dict:
        """Compute unrealized/realized PnL.

        ``mark_provider(token_id) -> Optional[float]`` lets the caller supply a
        fresh midpoint per token (defaults to None → unrealized stays at cost).
        """
        realized = 0.0
        with self.engine.connect() as conn:
            rrow = conn.execute(
                text("SELECT COALESCE(SUM(realized_pnl),0) FROM paper_orders WHERE realized_pnl IS NOT NULL")
            ).fetchone()
            realized = float(rrow[0]) if rrow and rrow[0] is not None else 0.0

            orows = conn.execute(
                text(
                    """
                    SELECT token_id, price, shares, notional_usdc, reward_est_daily_usdc, created_at
                    FROM paper_orders WHERE status='open'
                    """
                )
            ).fetchall()

        exposure = 0.0
        unrealized = 0.0
        reward_accrued = 0.0
        now = datetime.now(timezone.utc)
        for r in orows:
            token_id, px, shares, notional, reward_rate, created = r
            exposure += float(notional)
            mark = mark_provider(token_id) if mark_provider else None
            if mark is None:
                mark = float(px)
            # Mark-to-market on shares (BUY long): value change vs entry.
            unrealized += (float(mark) - float(px)) * float(shares)
            # Accrue LP reward pro-rata by days since open (capped, sanity only).
            try:
                opened = datetime.fromisoformat(created)
            except (TypeError, ValueError):
                opened = now
            if opened.tzinfo is None:
                opened = opened.replace(tzinfo=timezone.utc)
            days = max(0.0, (now - opened).total_seconds() / 86400.0)
            reward_accrued += float(reward_rate) * min(days, 30.0)

        return {
            "total_capital_usdc": self.total_capital,
            "open_exposure_usdc": round(exposure, 4),
            "remaining_capital_usdc": self.remaining_capital(),
            "unrealized_usdc": round(unrealized, 4),
            "realized_usdc": round(realized, 4),
            "reward_accrued_usdc": round(reward_accrued, 4),
            "net_usdc": round(realized + unrealized + reward_accrued, 4),
        }

    def close_all(self, mark_provider=None) -> int:
        """Mark all open paper orders closed at current marks. Returns count."""
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        closed = 0
        with self.engine.begin() as conn:
            rows = conn.execute(
                text("SELECT id, token_id, price, shares, notional_usdc FROM paper_orders WHERE status='open'")
            ).fetchall()
            for r in rows:
                oid, token_id, px, shares, notional = r
                mark = mark_provider(token_id) if mark_provider else float(px)
                if mark is None:
                    mark = float(px)
                realized = (float(mark) - float(px)) * float(shares)
                conn.execute(
                    text(
                        """
                        UPDATE paper_orders
                        SET status='closed', closed_at=:ts, close_price=:cp, realized_pnl=:pnl
                        WHERE id=:id
                        """
                    ),
                    {"ts": now_iso, "cp": float(mark), "pnl": float(realized), "id": oid},
                )
                closed += 1
        log.info("paper engine closed %d open orders", closed)
        return closed
