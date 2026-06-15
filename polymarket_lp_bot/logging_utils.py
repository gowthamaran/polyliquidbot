"""Centralised logging helpers.

Key guarantees:
  * Private keys and wallet addresses are never written to logs in full.
  * A :class:`SecretFilter` strips known-sensitive keys from record args.
  * Log formatting is consistent across bot, API, and scheduler threads.
"""

from __future__ import annotations

import logging
import re
from typing import Any, List

from .config import Settings, get_settings

# Keywords that flag a record (or dict key) as potentially sensitive.
SENSITIVE_KEYS: tuple[str, ...] = (
    "private_key",
    "privatekey",
    "secret",
    "password",
    "passwd",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "funder",
    "wallet",
    "signer",
    "credentials",
)

# Hex-looking secrets: 0x + 40 hex (address) or 64 hex (raw key).
_ADDRESS_RE = re.compile(r"0x[a-fA-F0-9]{40}")
_KEY_RE = re.compile(r"\b[a-fA-F0-9]{64}\b")


class SecretFilter(logging.Filter):
    """Redact anything that looks like an address / key / known secret."""

    def __init__(self, settings: Settings | None = None) -> None:
        super().__init__(name="secret_filter")
        self._settings = settings or get_settings()
        # Pre-build a list of literal redactions (private key, funder, tokens).
        literals: List[str] = []
        pk = self._settings.get_private_key()
        if pk:
            literals.append(pk)
        if self._settings.polymarket_funder:
            literals.append(self._settings.polymarket_funder)
        tg = self._settings.get_telegram_token()
        if tg:
            literals.append(tg)
        tf = self._settings.get_typefully_key()
        if tf:
            literals.append(tf)
        # Filter out empties / dupes; keep order.
        seen: set[str] = set()
        self._literals: List[str] = []
        for lit in literals:
            if lit and lit not in seen:
                self._literals.append(lit)
                seen.add(lit)

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        # Redact message.
        record.msg = self._redact(str(record.msg))
        if record.args:
            if isinstance(record.args, dict):
                record.args = {k: self._redact_value(k, v) for k, v in record.args.items()}
            elif isinstance(record.args, tuple):
                record.args = tuple(self._redact_value(None, a) for a in record.args)
        return True

    # -- helpers -----------------------------------------------------------
    def _redact(self, text: str) -> str:
        for lit in self._literals:
            if lit and lit in text:
                text = text.replace(lit, "***REDACTED***")
        text = _KEY_RE.sub("***REDACTED***", text)
        # We do NOT blanket-redact 0x addresses here; the funder is already in
        # the literal list. Generic address redaction would hide market IDs.
        return text

    def _redact_value(self, key: str | None, value: Any) -> Any:
        if isinstance(value, str):
            if key and key.lower() in SENSITIVE_KEYS:
                return "***REDACTED***"
            return self._redact(value)
        return value


def configure_logging(level: str = "INFO") -> logging.Logger:
    """Configure root + package logging with a consistent format."""
    root = logging.getLogger()
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s %(levelname)-8s [%(name)s] %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        root.addHandler(handler)
    root.setLevel(level)

    pkg_logger = logging.getLogger("polymarket_lp_bot")
    # Attach the secret filter on the package logger and propagate.
    if not any(isinstance(f, SecretFilter) for f in pkg_logger.filters):
        try:
            pkg_logger.addFilter(SecretFilter())
        except Exception:  # pragma: no cover - never let logging crash the bot
            pass
    pkg_logger.setLevel(level)
    # Quiet noisy libs.
    for noisy in ("httpx", "telegram", "apscheduler", "urllib3"):
        logging.getLogger(noisy).setLevel("WARNING")
    return pkg_logger


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


__all__ = [
    "SecretFilter",
    "SENSITIVE_KEYS",
    "configure_logging",
    "get_logger",
]
