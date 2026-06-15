"""Telegram application bootstrap.

Builds the ``python-telegram-bot`` v21 :class:`Application`, registers every
command, and provides ``run``/``build_application`` helpers used by main.py.

Access control: if ``TELEGRAM_CHAT_ID`` is set, only that chat may use the bot.
This prevents random users from running ``/approve``.
"""

from __future__ import annotations

import html
import logging
from typing import Optional

from telegram import Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
)

from ..config import Settings, get_settings
from ..logging_utils import get_logger
from . import commands as cmd

log = get_logger(__name__)


def _authorized(update: Update, settings: Settings) -> bool:
    """Allow only the configured chat id (if set)."""
    allowed = (settings.telegram_chat_id or "").strip()
    if not allowed:
        # If unset, allow — but log a warning. Production should always set it.
        return True
    if update.effective_chat is None:
        return False
    return str(update.effective_chat.id) == allowed


def _make_auth_wrapper(handler):
    """Wrap a handler with authorization + error handling."""

    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        settings = get_settings()
        if not _authorized(update, settings):
            log.warning(
                "unauthorized chat id=%s attempted command",
                update.effective_chat.id if update.effective_chat else None,
            )
            if update.message is not None:
                await update.message.reply_text("⛔ Unauthorized.")
            return
        try:
            await handler(update, context)
        except Exception as exc:  # noqa: BLE001
            log.exception("command %s failed", (update.message.text if update.message else "?"))
            try:
                if update.message is not None:
                    await update.message.reply_text(
                        f"❌ Error: {html.escape(str(exc)[:200])}"
                    )
            except Exception:  # noqa: BLE001
                pass

    return wrapper


COMMAND_MAP = {
    "help": cmd.cmd_help,
    "start": cmd.cmd_help,
    "status": cmd.cmd_status,
    "scan": cmd.cmd_scan,
    "trade": cmd.cmd_trade,
    "orders": cmd.cmd_orders,
    "pnl": cmd.cmd_pnl,
    "portfolio": cmd.cmd_portfolio,
    "mainnet_preflight": cmd.cmd_mainnet_preflight,
    "mainnet_preview": cmd.cmd_mainnet_preview,
    "arm": cmd.cmd_arm,
    "approve": cmd.cmd_approve,
    "disarm": cmd.cmd_disarm,
    "x_preview": cmd.cmd_x_preview,
    "x_queue": cmd.cmd_x_queue,
    "x_settings": cmd.cmd_x_settings,
    "pause": cmd.cmd_pause,
    "resume": cmd.cmd_resume,
}


def build_application(settings: Optional[Settings] = None) -> Application:
    """Construct the Telegram Application with all handlers registered."""
    settings = settings or get_settings()
    token = settings.get_telegram_token()
    if not token:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN is not set. Configure it in .env before starting."
        )

    application: Application = (
        ApplicationBuilder().token(token).build()
    )

    for name, handler in COMMAND_MAP.items():
        application.add_handler(CommandHandler(name, _make_auth_wrapper(handler)))

    # Publish the command list to Telegram so users get autocomplete once running.
    application.post_init = _post_init

    log.info("telegram application built with %d commands", len(COMMAND_MAP))
    return application


async def _post_init(app: Application) -> None:
    try:
        await app.bot.set_my_commands(
            [(name, name) for name in COMMAND_MAP.keys()]
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("set_my_commands failed: %s", exc)


def run_polling(settings: Optional[Settings] = None) -> None:
    """Run the bot in long-polling mode (blocks)."""
    application = build_application(settings)
    log.info("starting telegram polling…")
    application.run_polling(allowed_updates=Update.ALL_TYPES)
