"""Application configuration loaded from environment variables.

All secrets are kept as :class:`pydantic.SecretStr` and never serialized to
plain text by accident. Use :meth:`Settings.mask` / :func:`mask_value` when
displaying wallet addresses or keys in logs, Telegram messages, or DB rows.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _parse_keywords(raw: str) -> List[str]:
    """Split a comma separated keyword list, lowercased and stripped."""
    if not raw:
        return []
    return [k.strip().lower() for k in raw.split(",") if k.strip()]


class Settings(BaseSettings):
    """Strongly typed, validated configuration for the whole bot."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ---- Telegram ----------------------------------------------------------
    telegram_bot_token: SecretStr = Field(default=SecretStr(""))
    telegram_chat_id: str = Field(default="")

    # ---- Polymarket wallet -------------------------------------------------
    polymarket_private_key: SecretStr = Field(default=SecretStr(""))
    polymarket_funder: str = Field(default="")
    polymarket_signature_type: int = Field(default=2)

    # ---- Endpoints ---------------------------------------------------------
    clob_base_url: str = Field(default="https://clob.polymarket.com")
    gamma_base_url: str = Field(default="https://gamma-api.polymarket.com")
    data_api_base_url: str = Field(default="https://data-api.polymarket.com")
    chain_id: int = Field(default=137)

    # ---- Trading mode / safety switches -----------------------------------
    trading_mode: Literal["paper", "live"] = Field(default="paper")
    live_trading_enabled: bool = Field(default=False)
    mainnet_enabled: bool = Field(default=False)
    mainnet_execution_armed: bool = Field(default=False)
    mainnet_approve_live_order: bool = Field(default=False)
    mainnet_approve_id: str = Field(default="")
    mainnet_manual_approval_only: bool = Field(default=True)

    # ---- Capital caps ------------------------------------------------------
    max_total_capital_usdc: float = Field(default=30.0, ge=0)
    max_order_usdc: float = Field(default=5.0, ge=0)
    min_order_usdc: float = Field(default=1.0, ge=0)

    # ---- SQLite paths ------------------------------------------------------
    paper_db_path: str = Field(default="data/paper_pnl.sqlite")
    approval_db_path: str = Field(default="data/mainnet_approvals.sqlite")

    # ---- Reward sanity guards ---------------------------------------------
    mainnet_block_suspicious_reward: bool = Field(default=True)
    mainnet_max_expected_daily_pct: float = Field(default=15.0, ge=0)
    mainnet_max_expected_reward_usdc: float = Field(default=0.75, ge=0)
    mainnet_min_expected_reward_usdc: float = Field(default=0.03, ge=0)

    # ---- Topic / keyword risk blocks --------------------------------------
    mainnet_block_topic_risk: bool = Field(default=True)
    mainnet_block_title_keywords: str = Field(
        default="trump,allah,religion,religious,israel,iran,gaza,hamas,war,"
        "missile,assassination,death,terror,airspace"
    )

    # ---- Content bot -------------------------------------------------------
    content_mode: Literal["draft", "publish"] = Field(default="draft")
    typefully_api_key: SecretStr = Field(default=SecretStr(""))
    typefully_mode: Literal["draft", "publish"] = Field(default="draft")

    # ---- Scanner behaviour -------------------------------------------------
    scan_markets_limit: int = Field(default=100, ge=1)
    scan_top_n: int = Field(default=10, ge=1)
    http_timeout_seconds: float = Field(default=15.0, ge=1)

    # ---------------------------------------------------------------------
    # Derived helpers
    # ---------------------------------------------------------------------
    @property
    def blocked_keywords(self) -> List[str]:
        return _parse_keywords(self.mainnet_block_title_keywords)

    @property
    def paper_db_path_resolved(self) -> Path:
        return self._resolve_data_path(self.paper_db_path)

    @property
    def approval_db_path_resolved(self) -> Path:
        return self._resolve_data_path(self.approval_db_path)

    @staticmethod
    def _resolve_data_path(raw: str) -> Path:
        p = Path(raw)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    # ---------------------------------------------------------------------
    # Validation
    # ---------------------------------------------------------------------
    @field_validator("polymarket_funder")
    @classmethod
    def _validate_funder(cls, v: str) -> str:
        if not v:
            return v  # may be empty in paper-only deployments
        v = v.strip()
        if not v.lower().startswith("0x"):
            raise ValueError("POLYMARKET_FUNDER must start with 0x")
        if len(v) != 42:
            raise ValueError("POLYMARKET_FUNDER must be a 20-byte 0x address (42 chars)")
        return v

    @field_validator("polymarket_signature_type")
    @classmethod
    def _validate_sig_type(cls, v: int) -> int:
        if v not in (0, 1, 2):
            raise ValueError("POLYMARKET_SIGNATURE_TYPE must be one of 0, 1, 2")
        return v

    @field_validator("max_order_usdc", "min_order_usdc", "max_total_capital_usdc")
    @classmethod
    def _positive(cls, v: float) -> float:
        if v < 0:
            raise ValueError("capital caps must be >= 0")
        return v

    # ---------------------------------------------------------------------
    # Secrets access
    # ---------------------------------------------------------------------
    def get_private_key(self) -> str:
        """Return the raw private key. Use only where strictly required."""
        return self.polymarket_private_key.get_secret_value()

    def get_telegram_token(self) -> str:
        return self.telegram_bot_token.get_secret_value()

    def get_typefully_key(self) -> str:
        return self.typefully_api_key.get_secret_value()

    # ---------------------------------------------------------------------
    # Safety helpers
    # ---------------------------------------------------------------------
    def is_safe_default(self) -> bool:
        """True only when the bot is in the safe, paper-only default state."""
        return (
            self.trading_mode == "paper"
            and not self.live_trading_enabled
            and not self.mainnet_enabled
            and not self.mainnet_execution_armed
            and not self.mainnet_approve_live_order
            and self.mainnet_manual_approval_only
        )

    def masked_funder(self) -> str:
        return mask_value(self.polymarket_funder)

    def masked_signer_preview(self) -> str:
        """A short, safe hint of which key is configured (no key material)."""
        pk = self.polymarket_private_key.get_secret_value()
        if not pk:
            return "<not set>"
        # Show only last 4 hex chars of the key, nothing more.
        tail = pk[-4:] if len(pk) >= 4 else ""
        return f"0x…{tail}" if tail else "<set>"


def mask_value(value: str, keep_prefix: int = 6, keep_suffix: int = 4) -> str:
    """Mask a wallet address / secret for logging.

    Example: ``0xAbCd…1234``. Empty input returns ``<empty>``.
    """
    if not value:
        return "<empty>"
    if len(value) <= keep_prefix + keep_suffix:
        return "<hidden>"
    return f"{value[:keep_prefix]}…{value[-keep_suffix:]}"


# Module-level singleton, lazily re-read so tests / Docker can override env.
_cached: Optional[Settings] = None


def get_settings(refresh: bool = False) -> Settings:
    """Return a cached :class:`Settings`, optionally forcing a re-read."""
    global _cached
    if refresh or _cached is None:
        _cached = Settings()
    return _cached


def reset_settings_cache() -> None:
    """Drop the cached settings (used by tests / runtime env changes)."""
    global _cached
    _cached = None


def env_truthy(name: str) -> bool:
    """Read a truthy boolean directly from the process environment."""
    return str(os.environ.get(name, "")).strip().lower() in {"1", "true", "yes", "on"}
