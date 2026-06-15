"""Liquidity-mining reward discovery + sanity filtering.

Polymarket exposes per-market liquidity rewards via the Data API
(https://data-api.polymarket.com). Reward programs change often and the
payload shape varies, so we parse defensively and *always* run the result
through :func:`check_reward_sanity` before trusting it.

Golden rule: **when in doubt, treat the reward as suspicious and reject.**
We never fabricate a reward value to make an opportunity look better.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

from ..config import Settings, get_settings
from ..logging_utils import get_logger
from ..models import RewardInfo

log = get_logger(__name__)


class RewardClient:
    """Reads liquidity reward data from the Polymarket Data API."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self.base_url = self.settings.data_api_base_url.rstrip("/")
        self.timeout = self.settings.http_timeout_seconds

    # -- low level ---------------------------------------------------------
    @retry(
        reraise=True,
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=8),
    )
    def _get(self, path: str, params: Dict[str, Any]) -> Any:
        url = f"{self.base_url}{path}"
        log.debug("rewards GET %s params=%s", url, params)
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(url, params=params)
            resp.raise_for_status()
            return resp.json()

    # -- public ------------------------------------------------------------
    def fetch_token_reward(self, token_id: str) -> RewardInfo:
        """Best-effort fetch of a token's daily reward.

        Returns a :class:`RewardInfo` with ``daily_reward_usdc`` possibly 0 and
        ``suspicious`` flagged by :func:`check_reward_sanity`. Missing/failed
        fetches yield a zero reward that is *not* suspicious (we simply don't
        know), so the strategy can still rank on spread/liquidity.
        """
        reward_usdc = 0.0
        source = "none"
        try:
            data = self._get("/rewards", {"token_id": token_id})
            reward_usdc, source = _extract_reward(data)
        except httpx.HTTPStatusError as exc:
            log.debug("rewards HTTP %s for token %s", exc.response.status_code, token_id)
        except Exception as exc:  # noqa: BLE001
            log.debug("rewards fetch failed for %s: %s", token_id, exc)

        info = RewardInfo(
            token_id=token_id,
            daily_reward_usdc=reward_usdc,
            source=source,
        )
        # Apply sanity checks (mutates suspicious/reason).
        check_reward_sanity(info, self.settings)
        return info


# ---------------------------------------------------------------------------
def _extract_reward(data: Any) -> tuple[float, str]:
    """Pull a numeric daily reward (USDC) out of various payload shapes."""
    if data is None:
        return 0.0, "none"
    # Direct dict with a daily field.
    if isinstance(data, dict):
        for key in ("daily_amount", "dailyAmount", "amount_per_day", "reward_per_day"):
            val = _fnum(data.get(key))
            if val is not None:
                return val, f"data-api:{key}"
        # Nested "rewards" block.
        nested = data.get("rewards")
        if isinstance(nested, dict):
            for key in ("daily_amount", "dailyAmount", "amount_per_day"):
                val = _fnum(nested.get(key))
                if val is not None:
                    return val, f"data-api:rewards.{key}"
        # Annual/total split by 365.
        annual = _fnum(data.get("annual_amount") or data.get("rewards_per_year"))
        if annual is not None and annual > 0:
            return annual / 365.0, "data-api:annual/365"
    # List: pick the first record.
    if isinstance(data, list) and data:
        first = data[0]
        if isinstance(first, dict):
            for key in ("daily_amount", "dailyAmount", "amount_per_day"):
                val = _fnum(first.get(key))
                if val is not None:
                    return val, f"data-api:list.{key}"
    return 0.0, "none"


def _fnum(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not (f == f) or f in (float("inf"), float("-inf")):
        return None
    return f


def check_reward_sanity(info: RewardInfo, settings: Settings) -> RewardInfo:
    """Flag obviously fake/impossible reward values.

    A reward is *suspicious* if:
      * daily reward is negative or NaN
      * daily reward exceeds ``MAINNET_MAX_EXPECTED_REWARD_USDC`` (e.g. $0.75)
      * computed daily yield % exceeds ``MAINNET_MAX_EXPECTED_DAILY_PCT``
        (we cap implied yield using a $5 reference stake)

    These are guards, not estimates — when tripped the strategy will refuse to
    use the reward for mainnet approvals.
    """
    r = info.daily_reward_usdc
    info.reason = ""

    if r != r or r < 0:
        info.suspicious = True
        info.reason = "reward is NaN or negative"
        return info

    if r > settings.mainnet_max_expected_reward_usdc and r > 0:
        info.suspicious = True
        info.reason = (
            f"daily reward {r:.4f} USDC > cap "
            f"{settings.mainnet_max_expected_reward_usdc:.4f}"
        )
        return info

    # Implied daily yield on a $5 reference stake (smallest realistic LP size).
    ref_stake = max(settings.min_order_usdc, 1.0)
    implied_daily_pct = (r / ref_stake) * 100.0
    info.daily_yield_pct = round(implied_daily_pct, 4) if r > 0 else None
    if (
        settings.mainnet_block_suspicious_reward
        and implied_daily_pct > settings.mainnet_max_expected_daily_pct
        and r > 0
    ):
        info.suspicious = True
        info.reason = (
            f"implied daily yield {implied_daily_pct:.2f}% > cap "
            f"{settings.mainnet_max_expected_daily_pct:.2f}%"
        )
    return info
