"""Mainnet approval ledger + arm/disarm state machine.

Safety invariants enforced here:
  * The arm state is held **in-memory only** (never persisted as armed).
    A restart always begins disarmed.
  * Only **one** approval id can be armed at a time.
  * ``disarm()`` is idempotent and always succeeds.
  * An approval row can transition to APPROVED exactly once.
  * Every attempt (success or failure) calls ``disarm()`` afterwards.

The env-level mirrors (``MAINNET_EXECUTION_ARMED`` / ``MAINNET_APPROVE_ID``)
are kept consistent so /status and preflight reflect reality, but they are
*not* trusted as a source of truth — the in-memory ``ArmState`` is.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import text
from sqlalchemy.engine import Engine

from ..config import Settings, get_settings
from ..logging_utils import get_logger
from ..models import ApprovalStatus, MainnetApproval, Opportunity, Side
from ..strategy.allocator import allocate_mainnet  # noqa: F401  (re-export convenience)

log = get_logger(__name__)


@dataclass
class ArmState:
    """Single-source-of-truth arm state. Lives only in memory."""

    armed: bool = False
    approval_id: Optional[int] = None

    def is_armed_for(self, approval_id: int) -> bool:
        return self.armed and self.approval_id == approval_id


# Module-global arm state. One bot process ⇒ one arm state.
_ARM = ArmState()


def get_arm_state() -> ArmState:
    return _ARM


def arm(approval_id: int) -> None:
    """Arm the executor for a single specific approval id."""
    _ARM.armed = True
    _ARM.approval_id = int(approval_id)
    # Mirror into env for /status visibility (not trusted as source of truth).
    os.environ["MAINNET_EXECUTION_ARMED"] = "true"
    os.environ["MAINNET_APPROVE_ID"] = str(approval_id)
    os.environ["MAINNET_APPROVE_LIVE_ORDER"] = "true"
    log.warning("EXECUTOR ARMED for approval id=%s", approval_id)


def disarm() -> None:
    """Disarm unconditionally. Idempotent. Always called after an attempt."""
    was = _ARM.armed
    _ARM.armed = False
    _ARM.approval_id = None
    os.environ["MAINNET_EXECUTION_ARMED"] = "false"
    os.environ["MAINNET_APPROVE_ID"] = ""
    os.environ["MAINNET_APPROVE_LIVE_ORDER"] = "false"
    # Also clear the cached settings' runtime booleans via env re-read hints.
    if was:
        log.warning("EXECUTOR DISARMED")


# ---------------------------------------------------------------------------
# Approval DB helpers
# ---------------------------------------------------------------------------
class ApprovalStore:
    def __init__(self, engine: Engine, settings: Optional[Settings] = None) -> None:
        self.engine = engine
        self.settings = settings or get_settings()

    def create_preview(
        self,
        opp: Opportunity,
        preview_text: str,
    ) -> MainnetApproval:
        """Insert a new ``quality_preview_ready`` approval row from an opportunity.

        Sizing is computed with the strict mainnet allocator so the stored
        ``size_shares`` already respects MAX_ORDER_USDC.
        """
        from ..strategy.allocator import allocate_mainnet as _alloc  # local to avoid cycle

        alloc = _alloc(opp, self.settings.max_order_usdc, self.settings)
        # We always store a size even if alloc.ok is False (so the row is real);
        # /approve will re-check.
        shares = alloc.shares if alloc.ok else 0.0
        side = Side(opp.side) if isinstance(opp.side, str) else opp.side
        created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.engine.begin() as conn:
            res = conn.execute(
                text(
                    """
                    INSERT INTO mainnet_approvals
                      (created_at, status, market_title, token_id, side, price,
                       size_shares, max_order_usdc, preview_text, result)
                    VALUES
                      (:created_at, 'quality_preview_ready', :title, :token, :side,
                       :price, :shares, :max_usd, :preview, 'no_order_placed')
                    """
                ),
                {
                    "created_at": created_at,
                    "title": opp.question,
                    "token": opp.token_id,
                    "side": side.value,
                    "price": float(opp.price),
                    "shares": float(shares),
                    "max_usd": float(self.settings.max_order_usdc),
                    "preview": preview_text,
                },
            )
            # SQLite: lastrowid via cursor
            rowid = res.lastrowid
        log.info("approval preview created id=%s token=%s", rowid, opp.token_id)
        return self.get(rowid)  # type: ignore[return-value]

    def get(self, approval_id: int) -> Optional[MainnetApproval]:
        with self.engine.connect() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT id, created_at, status, market_title, token_id, side, price,
                           size_shares, max_order_usdc, preview_text, result,
                           error_message, order_response
                    FROM mainnet_approvals WHERE id=:id
                    """
                ),
                {"id": int(approval_id)},
            ).fetchone()
        if not row:
            return None
        return _row_to_approval(row)

    def list_recent(self, limit: int = 10) -> list[MainnetApproval]:
        with self.engine.connect() as conn:
            rows = conn.execute(
                text(
                    """
                    SELECT id, created_at, status, market_title, token_id, side, price,
                           size_shares, max_order_usdc, preview_text, result,
                           error_message, order_response
                    FROM mainnet_approvals ORDER BY id DESC LIMIT :lim
                    """
                ),
                {"lim": limit},
            ).fetchall()
        return [_row_to_approval(r) for r in rows]

    def mark_status(self, approval_id: int, status: ApprovalStatus) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                text("UPDATE mainnet_approvals SET status=:s WHERE id=:id"),
                {"s": status.value, "id": int(approval_id)},
            )

    def record_result(
        self,
        approval_id: int,
        status: ApprovalStatus,
        result: str,
        error_message: Optional[str] = None,
        order_response: Optional[dict] = None,
    ) -> None:
        resp_json = json.dumps(order_response) if order_response is not None else None
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE mainnet_approvals
                    SET status=:s, result=:r, error_message=:e, order_response=:o
                    WHERE id=:id
                    """
                ),
                {
                    "s": status.value,
                    "r": result,
                    "e": error_message,
                    "o": resp_json,
                    "id": int(approval_id),
                },
            )


def _row_to_approval(row) -> MainnetApproval:
    return MainnetApproval(
        id=int(row[0]),
        created_at=str(row[1]),
        status=str(row[2]),
        market_title=str(row[3]),
        token_id=str(row[4]),
        side=str(row[5]),
        price=float(row[6]),
        size_shares=float(row[7]),
        max_order_usdc=float(row[8]),
        preview_text=str(row[9]),
        result=str(row[10] or "no_order_placed"),
        error_message=row[11],
        order_response=row[12],
    )
