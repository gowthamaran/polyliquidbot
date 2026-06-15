"""Gamma API client — fetches active Polymarket markets.

Docs: https://gamma-api.polymarket.com/markets

We only read public market metadata here. No auth, no keys, no writes.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

from ..config import Settings, get_settings
from ..logging_utils import get_logger
from ..models import Market, MarketOutcome

log = get_logger(__name__)


class GammaClient:
    """Thin, resilient HTTP wrapper around the Gamma REST API."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self.base_url = self.settings.gamma_base_url.rstrip("/")
        self.timeout = self.settings.http_timeout_seconds

    # -- low level ---------------------------------------------------------
    @retry(
        reraise=True,
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=8),
    )
    def _get(self, path: str, params: Dict[str, Any]) -> Any:
        url = f"{self.base_url}{path}"
        log.debug("gamma GET %s params=%s", url, params)
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(url, params=params)
            resp.raise_for_status()
            return resp.json()

    # -- public ------------------------------------------------------------
    def fetch_active_markets(self, limit: int = 100, offset: int = 0) -> List[Market]:
        """Fetch active, open, non-closed markets from Gamma.

        We request ``active=true`` and ``closed=false`` and then defensively
        re-validate each record, because the upstream filters are imperfect.
        """
        params = {
            "active": "true",
            "closed": "false",
            "limit": int(limit),
            "offset": int(offset),
            "order": "volume24hr",
            "ascending": "false",
        }
        try:
            data = self._get("/markets", params)
        except Exception as exc:  # noqa: BLE001
            log.error("gamma fetch_active_markets failed: %s", exc)
            return []

        if not isinstance(data, list):
            log.warning("gamma returned non-list payload: %r", type(data).__name__)
            return []

        markets: List[Market] = []
        for raw in data:
            m = self._parse_market(raw)
            if m is not None:
                markets.append(m)
        log.info("gamma fetched %d valid active markets", len(markets))
        return markets

    # -- parsing -----------------------------------------------------------
    @staticmethod
    def _parse_market(raw: Dict[str, Any]) -> Optional[Market]:
        """Normalize a Gamma market record into a :class:`Market`.

        Rejects records that lack a condition id or any token id, since those
        are required to ever place an order.
        """
        if not isinstance(raw, dict):
            return None

        condition_id = (raw.get("conditionId") or raw.get("condition_id") or "").strip()
        question = (raw.get("question") or raw.get("title") or "").strip()
        if not condition_id or not question:
            return None

        # Outcomes / tokens: Polymarket stores them as parallel arrays.
        clob_token_ids = raw.get("clobTokenIds")
        outcomes_raw = raw.get("outcomes")
        tokens: list[str] = _as_str_list(clob_token_ids)
        outcomes_names = _as_str_list(outcomes_raw)

        parsed_outcomes: list[MarketOutcome] = []
        # Prefer explicit token list; fall back to outcome count parity.
        if tokens:
            for i, tok in enumerate(tokens):
                name = outcomes_names[i] if i < len(outcomes_names) else f"Outcome {i}"
                parsed_outcomes.append(MarketOutcome(token_id=tok, outcome=name))
        else:
            # Some markets expose tokens inside nested clob structure.
            clob = raw.get("clob") if isinstance(raw.get("clob"), dict) else None
            if clob and isinstance(clob.get("tokens"), list):
                for i, tok in enumerate(clob["tokens"]):
                    tok_id = (tok.get("token_id") or tok.get("tokenId")) if isinstance(tok, dict) else None
                    if not tok_id:
                        continue
                    name = tok.get("outcome") if isinstance(tok, dict) else None
                    parsed_outcomes.append(MarketOutcome(token_id=str(tok_id), outcome=name or f"Outcome {i}"))

        if not parsed_outcomes:
            # Cannot trade a market with no tokens.
            return None

        # Numeric fields with safe coercion.
        liquidity = _to_float(raw.get("liquidity") or raw.get("liquidityNum"))
        volume = _to_float(raw.get("volume") or raw.get("volumeNum"))
        volume24h = _to_float(raw.get("volume24hr") or raw.get("volume24h"))

        return Market(
            condition_id=condition_id,
            question=question,
            slug=raw.get("slug"),
            active=bool(raw.get("active", True)),
            closed=bool(raw.get("closed", False)),
            outcomes=parsed_outcomes,
            liquidity=liquidity,
            volume=volume,
            volume24h=volume24h,
            end_date=raw.get("endDate") or raw.get("end_date_iso"),
            description=raw.get("description"),
            raw=raw,
        )


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _as_str_list(val: Any) -> List[str]:
    """Gamma sometimes returns JSON-encoded strings for arrays."""
    if val is None:
        return []
    if isinstance(val, str):
        # Could be '["Yes","No"]' or comma separated.
        import json

        try:
            parsed = json.loads(val)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except json.JSONDecodeError:
            return [x.strip() for x in val.split(",") if x.strip()]
        return []
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    return []


def _to_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not (f == f) or f in (float("inf"), float("-inf")):  # NaN/inf guard
        return None
    return f


def fetch_active_markets(limit: int = 100) -> List[Market]:
    """Convenience module-level wrapper used by the scanner."""
    return GammaClient().fetch_active_markets(limit=limit)
