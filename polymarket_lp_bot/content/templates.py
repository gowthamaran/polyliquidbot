"""Content templates — text skeletons for X/Typefully drafts.

All templates are *informational only* and include a clear risk note. They
never promise profit or guarantee outcomes. Numbers are interpolated from real
scan data only.
"""

from __future__ import annotations

HOOK_TEMPLATES = (
    "Found a Polymarket LP setup worth watching:",
    "Prediction-market yield scan — one setup stands out:",
    "Scanning Polymarket liquidity rewards. This one looks sane:",
    "Quick Polymarket LP scan — a real (not hype) opportunity:",
)

RISK_NOTE = "Not financial advice. Bookmark this if you track prediction market yield."

# ---------------------------------------------------------------------------
def build_post(
    *,
    title: str,
    spread: float | None,
    reward_per_day: float | None,
    daily_yield_pct: float | None,
    score: float | None,
    hook: str = HOOK_TEMPLATES[0],
    bullets: list[str] | None = None,
) -> str:
    """Compose a single X-style draft from real scan metrics."""
    bullets = bullets or []
    parts: list[str] = [hook, "", f"Market: {title}"]

    if spread is not None:
        parts.append(f"Spread: {spread*100:.2f}%")
    if reward_per_day is not None and reward_per_day > 0:
        parts.append(f"Est reward/day: ${reward_per_day:.3f}")
    if daily_yield_pct is not None and daily_yield_pct > 0:
        parts.append(f"Est daily yield: {daily_yield_pct:.2f}%")

    if bullets:
        parts.append("Why it matters:")
        for b in bullets:
            parts.append(f"> {b}")

    if score is not None:
        parts.append(f"Opportunity score: {score:.1f}/10")

    parts.append("")
    parts.append(RISK_NOTE)
    return "\n".join(parts)


def bullets_for(opportunity_score: float, reward_suspicious: bool, topic_risky: bool) -> list[str]:
    """Pick honest bullets based on the opportunity's real attributes."""
    b: list[str] = []
    if opportunity_score >= 8:
        b.append("strong overall setup")
    elif opportunity_score >= 7:
        b.append("acceptable setup")
    if not reward_suspicious:
        b.append("reward looks sane")
    if not topic_risky:
        b.append("low-risk topic")
    if reward_suspicious:
        b.append("⚠️ reward flagged as suspicious — verify manually")
    if topic_risky:
        b.append("⚠️ sensitive topic — skipped for real money")
    if not b:
        b.append("thin signal — educational only")
    return b
