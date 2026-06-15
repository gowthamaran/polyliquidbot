"""CLOB HTTP client — fetches public orderbook / price data.

This wraps the public CLOB REST endpoints (no signing required):
  * GET /book?token_id=…           → full order book
  * GET /price?token_id=…&side=…   → best price for a side
  * GET /midpoint?token_id=…       → midpoint

Signed order creation / posting is handled separately in
:mod:`polymarket_lp_bot.execution.mainnet_executor` via ``py_clob_client``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

from ..config import Settings, get_settings
from ..logging_utils import get_logger

log = get_logger(__name__)


class ClobPublicClient:
    """Read-only access to the public CLOB REST API."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self.base_url = self.settings.clob_base_url.rstrip("/")
        self.timeout = self.settings.http_timeout_seconds

    # -- low level ---------------------------------------------------------
    @retry(
        reraise=True,
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=8),
    )
    def _get(self, path: str, params: Dict[str, Any]) -> Any:
        url = f"{self.base_url}{path}"
        log.debug("clob GET %s params=%s", url, params)
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(url, params=params)
            resp.raise_for_status()
            return resp.json()

    # -- public ------------------------------------------------------------
    def get_book(self, token_id: str) -> Dict[str, Any]:
        """Return the raw aggregated book for a token.

        Polymarket returns ``{"market": "...", "asset_id": ..., "bids": [...],
        "asks": [...]}`` where each level is ``{"price": "0.51", "size": "120"}``.
        """
        try:
            data = self._get("/book", {"token_id": token_id})
        except Exception as exc:  # noqa: BLE001
            log.warning("clob get_book failed for %s: %s", token_id, exc)
            return {}
        return data if isinstance(data, dict) else {}

    def get_price(self, token_id: str, side: str) -> Optional[float]:
        """Best bid (side=BUY) or best ask (side=SELL) for a token."""
        try:
            data = self._get("/price", {"token_id": token_id, "side": side})
        except Exception as exc:  # noqa: BLE001
            log.debug("clob get_price failed for %s/%s: %s", token_id, side, exc)
            return None
        return _coerce_price(data)

    def get_midpoint(self, token_id: str) -> Optional[float]:
        try:
            data = self._get("/midpoint", {"token_id": token_id})
        except Exception as exc:  # noqa: BLE001
            log.debug("clob get_midpoint failed for %s: %s", token_id, exc)
            return None
        return _coerce_price(data)

    def get_midpoints_and_books(self, token_ids: List[str]) -> Dict[str, Dict[str, Any]]:
        """Bulk fetch midpoint + book for a list of tokens (one HTTP each).

        Failures for a single token do not abort the rest.
        """
        out: Dict[str, Dict[str, Any]] = {}
        for tid in token_ids:
            out[tid] = {
                "midpoint": self.get_midpoint(tid),
                "best_bid": self.get_price(tid, "BUY"),
                "best_ask": self.get_price(tid, "SELL"),
                "book": self.get_book(tid),
            }
        return out


# ---------------------------------------------------------------------------
def _coerce_price(data: Any) -> Optional[float]:
    """Polymarket returns ``{"price": "0.51"}`` or sometimes a bare number."""
    if data is None:
        return None
    if isinstance(data, dict):
        val = data.get("price", data.get("mid"))
    else:
        val = data
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not (f == f) or f in (float("inf"), float("-inf")):
        return None
    return f
