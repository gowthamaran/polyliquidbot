"""X / Typefully draft generator.

Turns a list of real :class:`Opportunity` objects into 3–5 honest post drafts.
Never fabricates metrics. Drafts are stored in the content_drafts table with
``published=0`` and ``mode=draft`` by default.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import text
from sqlalchemy.engine import Engine

from ..config import Settings, get_settings
from ..logging_utils import get_logger
from ..models import ContentDraft, Opportunity
from .templates import HOOK_TEMPLATES, bullets_for, build_post

log = get_logger(__name__)

MIN_DRAFTS = 3
MAX_DRAFTS = 5


@dataclass
class DraftBundle:
    drafts: List[ContentDraft]
    saved: int


def generate_drafts(opps: List[Opportunity], n: int = MAX_DRAFTS) -> List[ContentDraft]:
    """Produce 3–5 content drafts from real opportunities.

    If fewer than ``MIN_DRAFTS`` opportunities exist, we still return what we
    have (never padded with fake data).
    """
    ranked = sorted(opps, key=lambda o: o.opportunity_score, reverse=True)
    n = max(MIN_DRAFTS, min(MAX_DRAFTS, n))
    selected = ranked[:n]
    drafts: List[ContentDraft] = []
    for i, opp in enumerate(selected):
        hook = HOOK_TEMPLATES[i % len(HOOK_TEMPLATES)]
        bullets = bullets_for(opp.opportunity_score, opp.reward_suspicious, opp.topic_risky)
        body = build_post(
            title=opp.question,
            spread=opp.spread_pct,
            reward_per_day=opp.daily_reward_usdc,
            daily_yield_pct=opp.daily_yield_pct,
            score=opp.opportunity_score,
            hook=hook,
            bullets=bullets,
        )
        drafts.append(
            ContentDraft(
                market_title=opp.question,
                spread=opp.spread_pct,
                reward_per_day=opp.daily_reward_usdc,
                daily_yield_pct=opp.daily_yield_pct,
                body=body,
                score=opp.opportunity_score,
            )
        )
    return drafts


def save_drafts(engine: Engine, drafts: List[ContentDraft], mode: str = "draft") -> int:
    """Persist drafts to ``content_drafts`` with published=0. Returns count."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    saved = 0
    with engine.begin() as conn:
        for d in drafts:
            conn.execute(
                text(
                    """
                    INSERT INTO content_drafts
                      (created_at, market_title, token_id, body, score, mode, published)
                    VALUES (:ts, :title, NULL, :body, :score, :mode, 0)
                    """
                ),
                {
                    "ts": now,
                    "title": d.market_title,
                    "body": d.body,
                    "score": d.score,
                    "mode": mode,
                },
            )
            saved += 1
    log.info("saved %d content drafts (mode=%s)", saved, mode)
    return saved


def list_recent_drafts(engine: Engine, limit: int = 10) -> List[ContentDraft]:
    rows = None
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT market_title, body, score, mode, published
                FROM content_drafts ORDER BY id DESC LIMIT :lim
                """
            ),
            {"lim": limit},
        ).fetchall()
    out: List[ContentDraft] = []
    for r in rows:
        out.append(
            ContentDraft(
                market_title=r[0],
                spread=None,
                reward_per_day=None,
                daily_yield_pct=None,
                body=r[1],
                score=float(r[2]) if r[2] is not None else None,
            )
        )
    return out


def generate_and_save(
    engine: Engine, opps: List[Opportunity], settings: Optional[Settings] = None
) -> DraftBundle:
    settings = settings or get_settings()
    drafts = generate_drafts(opps)
    saved = save_drafts(engine, drafts, mode=settings.content_mode)
    return DraftBundle(drafts=drafts, saved=saved)
