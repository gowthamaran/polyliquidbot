"""FastAPI app: health, status, latest opportunities, approvals.

This is a read-only status surface. It **never** exposes secrets and **never**
triggers mainnet execution. All data comes from the local SQLite databases.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from fastapi import FastAPI
from pydantic import BaseModel

from ..config import Settings, get_settings, mask_value
from ..execution.approvals import ApprovalStore, get_arm_state
from ..logging_utils import get_logger
from ..storage.db import get_database
from ..strategy.paper_engine import PaperEngine
from sqlalchemy import text

log = get_logger(__name__)


class HealthResponse(BaseModel):
    status: str
    version: str
    safe_default: bool


class StatusResponse(BaseModel):
    trading_mode: str
    safe_default: bool
    live_trading_enabled: bool
    mainnet_enabled: bool
    mainnet_manual_approval_only: bool
    armed: bool
    armed_approval_id: Optional[int]
    masked_signer: str
    masked_funder: str
    signature_type: int
    max_order_usdc: float
    max_total_capital_usdc: float
    paper: Dict[str, Any]


class OpportunityModel(BaseModel):
    condition_id: str
    token_id: str
    question: str
    side: str
    price: float
    spread_pct: float
    daily_reward_usdc: float
    daily_yield_pct: float
    opportunity_score: float
    reward_suspicious: bool
    topic_risky: bool
    reason: str


class ApprovalModel(BaseModel):
    id: int
    created_at: str
    status: str
    market_title: str
    token_id: str
    side: str
    price: float
    size_shares: float
    max_order_usdc: float
    result: str
    error_message: Optional[str] = None


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(
        title="PolyLiquidBot API",
        version="1.0.0",
        description="Read-only health/status surface. No secrets. No auto-execution.",
    )

    def _paper() -> PaperEngine:
        return PaperEngine(get_database().paper_engine, settings.max_total_capital_usdc)

    @app.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            version="1.0.0",
            safe_default=settings.is_safe_default(),
        )

    @app.get("/status", response_model=StatusResponse)
    async def status() -> StatusResponse:
        arm = get_arm_state()
        try:
            paper = _paper().pnl_summary()
        except Exception as exc:  # noqa: BLE001
            log.warning("pnl summary failed: %s", exc)
            paper = {}
        return StatusResponse(
            trading_mode=settings.trading_mode,
            safe_default=settings.is_safe_default(),
            live_trading_enabled=settings.live_trading_enabled,
            mainnet_enabled=settings.mainnet_enabled,
            mainnet_manual_approval_only=settings.mainnet_manual_approval_only,
            armed=arm.armed,
            armed_approval_id=arm.approval_id,
            masked_signer=settings.masked_signer_preview(),
            masked_funder=mask_value(settings.polymarket_funder),
            signature_type=settings.polymarket_signature_type,
            max_order_usdc=settings.max_order_usdc,
            max_total_capital_usdc=settings.max_total_capital_usdc,
            paper=paper,
        )

    @app.get("/latest-opportunities", response_model=List[OpportunityModel])
    async def latest_opportunities() -> List[OpportunityModel]:
        # Return the most recent persisted scan snapshot if available.
        engine = get_database().paper_engine
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT top_json FROM scan_snapshots ORDER BY id DESC LIMIT 1")
            ).fetchone()
        if not row:
            return []
        try:
            data = json.loads(row[0])
        except Exception:  # noqa: BLE001
            return []
        out: List[OpportunityModel] = []
        for d in data:
            try:
                out.append(
                    OpportunityModel(
                        condition_id=d.get("condition_id", ""),
                        token_id=d.get("token_id", ""),
                        question=d.get("question", ""),
                        side=d.get("side", "BUY"),
                        price=float(d.get("price", 0.0)),
                        spread_pct=float(d.get("spread_pct", 0.0)),
                        daily_reward_usdc=float(d.get("daily_reward_usdc", 0.0)),
                        daily_yield_pct=float(d.get("daily_yield_pct", 0.0)),
                        opportunity_score=float(d.get("opportunity_score", 0.0)),
                        reward_suspicious=bool(d.get("reward_suspicious", False)),
                        topic_risky=bool(d.get("topic_risky", False)),
                        reason=d.get("reason", ""),
                    )
                )
            except Exception as exc:  # noqa: BLE001
                log.debug("skip opportunity row: %s", exc)
        return out

    @app.get("/approvals", response_model=List[ApprovalModel])
    async def approvals() -> List[ApprovalModel]:
        store = ApprovalStore(get_database().approval_engine, settings)
        rows = store.list_recent(limit=20)
        return [
            ApprovalModel(
                id=r.id,
                created_at=r.created_at,
                status=r.status,
                market_title=r.market_title,
                token_id=r.token_id,
                side=r.side,
                price=r.price,
                size_shares=r.size_shares,
                max_order_usdc=r.max_order_usdc,
                result=r.result,
                error_message=r.error_message,
            )
            for r in rows
        ]

    return app


# Module-level app for `uvicorn polymarket_lp_bot.api.server:app`
app = create_app()
