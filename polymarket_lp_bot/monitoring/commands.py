"""Telegram command handlers.

Each handler is a thin layer over the scanner / paper engine / approval store /
content modules. Handlers are sync-friendly because python-telegram-bot v21
runs them on its own executor; heavy network work runs in a thread via
``run_in_threadpool``-style helpers where needed.

Safety notes:
  * No secrets are ever echoed. Wallets are masked.
  * ``/approve`` is the only command that can cause a real order, and only
    when armed for the exact id.
  * A global ``paused`` flag (in-memory) stops background scans; it never
    disarms mainnet (disarm is explicit).
"""

from __future__ import annotations

import asyncio
import html
import logging
from typing import Optional

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from ..config import Settings, get_settings, mask_value
from ..content.typefully import TypefullyClient
from ..content.x_writer import (
    generate_and_save,
    generate_drafts,
    list_recent_drafts,
    save_drafts,
)
from ..execution.approvals import (
    ApprovalStore,
    arm,
    disarm,
    get_arm_state,
)
from ..execution.mainnet_executor import MainnetExecutor
from ..logging_utils import get_logger
from ..scanner import best_safe_opportunity, persist_scan_snapshot, scan_opportunities
from ..strategy.paper_engine import PaperEngine
from ..storage.db import get_database

log = get_logger(__name__)

# In-memory pause flag for the scheduler only (does NOT affect mainnet safety).
PAUSED = {"value": False}


def is_paused() -> bool:
    return PAUSED["value"]


def _fmt_money(x: Optional[float]) -> str:
    if x is None:
        return "n/a"
    return f"${x:,.2f}"


def _fmt_pct(x: Optional[float]) -> str:
    if x is None:
        return "n/a"
    return f"{x:.2f}%"


def _ensure_settings() -> Settings:
    return get_settings()


def _db():
    return get_database()


# ===========================================================================
# Basic / info commands
# ===========================================================================
async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        "<b>PolyLiquidBot — commands</b>\n\n"
        "<b>Analysis</b>\n"
        "/status — safe-mode + arm status (no secrets)\n"
        "/scan — scan Polymarket and rank opportunities\n"
        "/trade — place one paper order on the best opportunity\n"
        "/orders — list open paper orders\n"
        "/pnl — paper PnL summary\n"
        "/portfolio — paper exposure + remaining cap\n\n"
        "<b>Mainnet (manual, single-id approval)</b>\n"
        "/mainnet_preflight — check config/wallet safely\n"
        "/mainnet_preview — create an approval row (no order)\n"
        "/arm &lt;id&gt; — arm executor for ONE approval id\n"
        "/approve &lt;id&gt; — place one tiny post-only order (disarms after)\n"
        "/disarm — disarm immediately\n\n"
        "<b>Content</b>\n"
        "/x_preview — generate 3–5 X draft posts\n"
        "/x_queue — queue drafts to Typefully (draft by default)\n"
        "/x_settings — show content settings\n\n"
        "<b>Control</b>\n"
        "/pause — pause background scans\n"
        "/resume — resume background scans\n"
    )
    await _send(update, text)


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    s = _ensure_settings()
    arm = get_arm_state()
    db = _db()
    paper = PaperEngine(db.paper_engine, s.max_total_capital_usdc)
    try:
        pnl = paper.pnl_summary()
    except Exception as exc:  # noqa: BLE001
        log.warning("pnl summary failed: %s", exc)
        pnl = {}

    lines = [
        "<b>PolyLiquidBot status</b>",
        "",
        f"Trading mode: <b>{s.trading_mode}</b>",
        f"Safe default: {'✅ yes' if s.is_safe_default() else '⚠️ no'}",
        f"Live trading enabled: {s.live_trading_enabled}",
        f"Mainnet enabled: {s.mainnet_enabled}",
        f"Manual approval only: {s.mainnet_manual_approval_only}",
        "",
        f"Armed: {'⚠️ YES' if arm.armed else '✅ no'}",
        f"Armed approval id: {arm.approval_id if arm.approval_id is not None else '—'}",
        f"Background scans: {'paused' if is_paused() else 'running'}",
        "",
        f"Masked signer: <code>{s.masked_signer_preview()}</code>",
        f"Masked funder: <code>{mask_value(s.polymarket_funder)}</code>",
        f"Signature type: {s.polymarket_signature_type}",
        "",
        f"Total capital cap: {_fmt_money(s.max_total_capital_usdc)}",
        f"Max order cap: {_fmt_money(s.max_order_usdc)}",
        f"Paper exposure: {_fmt_money(pnl.get('open_exposure_usdc'))}",
        f"Paper remaining: {_fmt_money(pnl.get('remaining_capital_usdc'))}",
    ]
    await _send(update, "\n".join(lines))


# ===========================================================================
# Scan + paper trading
# ===========================================================================
async def cmd_scan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _send(update, "🔍 Scanning Polymarket (real data)…")
    try:
        opps = await _scan_async()
    except Exception as exc:  # noqa: BLE001
        log.error("scan failed: %s", exc)
        await _send(update, f"❌ Scan failed: {html.escape(str(exc)[:200])}")
        return
    if not opps:
        await _send(update, "No acceptable opportunities found right now (score ≥ 7).")
        return
    db = _db()
    try:
        persist_scan_snapshot(db.paper_engine, opps, mode="paper")
    except Exception as exc:  # noqa: BLE001
        log.warning("persist scan snapshot failed: %s", exc)

    lines = [f"<b>Top {len(opps[:8])} opportunities</b> (score ≥ 7)", ""]
    for o in opps[:8]:
        lines.append(
            f"• <b>{o.opportunity_score:.1f}</b> | spread {_fmt_pct(o.spread_pct*100)} "
            f"| rew ${o.daily_reward_usdc:.3f}/d | depth {_fmt_money(o.depth_usdc)}"
        )
        lines.append(f"   <i>{html.escape(o.question[:80])}</i>")
        if o.topic_risky:
            lines.append("   ⚠️ topic risky (no mainnet)")
        if o.reward_suspicious:
            lines.append("   ⚠️ reward suspicious")
    await _send(update, "\n".join(lines))


async def cmd_trade(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    s = _ensure_settings()
    if s.trading_mode != "paper":
        await _send(update, "🔒 Trading mode is not 'paper'. Refusing to auto-trade.")
        return
    await _send(update, "📜 Paper trade: scanning for best opportunity…")
    try:
        opps = await _scan_async()
    except Exception as exc:  # noqa: BLE001
        await _send(update, f"❌ Scan failed: {html.escape(str(exc)[:200])}")
        return
    db = _db()
    paper = PaperEngine(db.paper_engine, s.max_total_capital_usdc)
    result = paper.place_best(opps)
    if result is None:
        await _send(update, "No acceptable paper opportunity right now.")
        return
    opp, alloc, order = result
    text = (
        "✅ <b>Paper order placed</b>\n"
        f"{html.escape(opp.question[:80])}\n"
        f"Side: {order.side.value} @ {order.price:.4f}\n"
        f"Size: {order.shares:.2f} shares (${order.notional_usdc:.2f})\n"
        f"Score: {order.score:.1f}/10\n"
        f"Est reward/day: ${order.reward_est_daily_usdc:.3f}\n"
        f"Remaining cap: {_fmt_money(paper.remaining_capital())}"
    )
    await _send(update, text)


async def cmd_orders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db = _db()
    paper = PaperEngine(db.paper_engine, _ensure_settings().max_total_capital_usdc)
    orders = paper.list_open()
    if not orders:
        await _send(update, "No open paper orders.")
        return
    lines = [f"<b>{len(orders)} open paper order(s)</b>", ""]
    for o in orders[:15]:
        lines.append(
            f"• {o.side.value} {o.shares:.2f} @ {o.price:.4f} (${o.notional_usdc:.2f}) "
            f"score {o.score:.1f}"
        )
        lines.append(f"   <i>{html.escape(o.question[:70])}</i>")
    await _send(update, "\n".join(lines))


async def cmd_pnl(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db = _db()
    paper = PaperEngine(db.paper_engine, _ensure_settings().max_total_capital_usdc)
    pnl = paper.pnl_summary()
    text = (
        "<b>Paper PnL</b>\n"
        f"Exposure: {_fmt_money(pnl['open_exposure_usdc'])}\n"
        f"Unrealized: {_fmt_money(pnl['unrealized_usdc'])}\n"
        f"Realized: {_fmt_money(pnl['realized_usdc'])}\n"
        f"Reward accrued (capped): {_fmt_money(pnl['reward_accrued_usdc'])}\n"
        f"Net: {_fmt_money(pnl['net_usdc'])}\n"
        f"Remaining cap: {_fmt_money(pnl['remaining_capital_usdc'])}"
    )
    await _send(update, text)


async def cmd_portfolio(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db = _db()
    s = _ensure_settings()
    paper = PaperEngine(db.paper_engine, s.max_total_capital_usdc)
    exposure = paper.open_exposure_usdc()
    remaining = paper.remaining_capital()
    text = (
        "<b>Paper portfolio</b>\n"
        f"Total cap: {_fmt_money(s.max_total_capital_usdc)}\n"
        f"Open exposure: {_fmt_money(exposure)}\n"
        f"Remaining: {_fmt_money(remaining)}\n"
        f"Per-order cap: {_fmt_money(s.max_order_usdc)}"
    )
    await _send(update, text)


# ===========================================================================
# Mainnet preview / arm / approve / disarm
# ===========================================================================
async def cmd_mainnet_preflight(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    s = _ensure_settings()
    store = ApprovalStore(_db().approval_engine, s)
    executor = MainnetExecutor(store, s)
    checks = executor.preflight()
    lines = ["<b>Mainnet preflight</b> (no order, no secrets)", ""]
    for k, v in checks.items():
        if k in ("problems",):
            continue
        lines.append(f"{k}: <code>{html.escape(str(v))}</code>")
    if checks.get("problems"):
        lines.append("")
        lines.append("<b>Problems:</b>")
        for p in checks["problems"]:
            lines.append(f"• {html.escape(p)}")
    await _send(update, "\n".join(lines))


async def cmd_mainnet_preview(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    s = _ensure_settings()
    await _send(update, "🔎 Finding the best <b>safe</b> market for a mainnet preview…")
    try:
        opps = await _scan_async()
    except Exception as exc:  # noqa: BLE001
        await _send(update, f"❌ Scan failed: {html.escape(str(exc)[:200])}")
        return

    opp = best_safe_opportunity(opps, s)
    if opp is None:
        await _send(
            update,
            "No mainnet-safe opportunity right now (risky topics / suspicious "
            "rewards / no score ≥ 7 are excluded). Nothing to preview.",
        )
        return

    preview_text = (
        f"MAINNET PREVIEW (no order placed)\n"
        f"Market: {opp.question}\n"
        f"Token: {opp.token_id}\n"
        f"Side: {opp.side.value}\n"
        f"Price: {opp.price:.4f}\n"
        f"Spread: {opp.spread_pct*100:.2f}%\n"
        f"Reward/day: ${opp.daily_reward_usdc:.3f}\n"
        f"Yield/day: {opp.daily_yield_pct:.2f}%\n"
        f"Score: {opp.opportunity_score:.1f}/10\n"
        f"Max order cap: ${s.max_order_usdc:.2f}"
    )

    store = ApprovalStore(_db().approval_engine, s)
    approval = store.create_preview(opp, preview_text)
    text = (
        "<b>Mainnet preview ready</b> — <i>no order placed</i>\n"
        f"{html.escape(opp.question[:80])}\n"
        f"Token: <code>{opp.token_id}</code>\n"
        f"Side/Price: {opp.side.value} @ {opp.price:.4f}\n"
        f"Spread: {opp.spread_pct*100:.2f}% | Reward/day: ${opp.daily_reward_usdc:.3f}\n"
        f"Score: {opp.opportunity_score:.1f}/10\n\n"
        f"Approval ID: <b>{approval.id}</b>\n\n"
        "To place a real order:\n"
        f"  1) <code>/arm {approval.id}</code>\n"
        f"  2) <code>/approve {approval.id}</code>  (post-only, tiny, disarms after)"
    )
    await _send(update, text)


async def cmd_arm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args:
        await _send(update, "Usage: /arm <approval_id>")
        return
    try:
        aid = int(context.args[0])
    except ValueError:
        await _send(update, "Approval id must be an integer.")
        return
    s = _ensure_settings()
    store = ApprovalStore(_db().approval_engine, s)
    approval = store.get(aid)
    if approval is None:
        await _send(update, f"❌ Approval {aid} not found.")
        return
    arm(aid)
    await _send(
        update,
        f"⚠️ Executor <b>ARMED</b> for approval <b>{aid}</b> only.\n"
        f"Market: {html.escape(approval.market_title[:70])}\n"
        f"Side/Price: {approval.side} @ {approval.price:.4f}\n"
        f"Size: {approval.size_shares:.2f} shares\n\n"
        f"Next: <code>/approve {aid}</code> — one post-only GTC order, then auto-disarm.",
    )


async def cmd_approve(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args:
        await _send(update, "Usage: /approve <approval_id>")
        return
    try:
        aid = int(context.args[0])
    except ValueError:
        await _send(update, "Approval id must be an integer.")
        return
    s = _ensure_settings()
    db = _db()
    store = ApprovalStore(db.approval_engine, s)
    executor = MainnetExecutor(store, s)

    await _send(update, f"🔁 Processing approval {aid}… (will disarm after)")
    try:
        approval = executor.approve_and_place(aid)
    except ValueError as exc:
        await _send(update, f"❌ {html.escape(str(exc))}")
        return
    except Exception as exc:  # noqa: BLE001
        log.error("approve failed unexpectedly: %s", exc)
        await _send(update, f"❌ Unexpected error: {html.escape(str(exc)[:200])}")
        return

    arm_now = get_arm_state()
    if approval.result == "order_posted":
        body = (
            "✅ <b>Mainnet order posted</b> (post-only GTC)\n"
            f"Approval: {approval.id}\n"
            f"Market: {html.escape(approval.market_title[:70])}\n"
            f"Result: {approval.result}\n"
            f"Response: <code>{html.escape((approval.order_response or '')[:200])}</code>\n\n"
            "🔒 Executor disarmed automatically."
        )
    else:
        body = (
            f"🛑 <b>Approval {approval.id} not executed.</b>\n"
            f"Result: {approval.result}\n"
            f"Status: {approval.status}\n"
        )
        if approval.error_message:
            body += f"Error: <code>{html.escape(approval.error_message[:300])}</code>\n"
        body += "\n🔒 Executor disarmed automatically."
    await _send(update, body)


async def cmd_disarm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    disarm()
    await _send(update, "✅ Executor disarmed.")


# ===========================================================================
# Content
# ===========================================================================
async def cmd_x_preview(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _send(update, "✍️ Generating X drafts from latest scan…")
    try:
        opps = await _scan_async()
    except Exception as exc:  # noqa: BLE001
        await _send(update, f"❌ Scan failed: {html.escape(str(exc)[:200])}")
        return
    if not opps:
        await _send(update, "No opportunities to write about right now.")
        return
    drafts = generate_drafts(opps)
    db = _db()

    try:
        save_drafts(db.paper_engine, drafts, mode=_ensure_settings().content_mode)
    except Exception as exc:  # noqa: BLE001
        log.warning("save_drafts failed: %s", exc)

    await _send(update, f"📝 {len(drafts)} drafts generated (mode=draft, not published):")
    for i, d in enumerate(drafts, 1):
        await _send(update, f"<b>Draft {i}</b>\n<pre>{html.escape(d.body)}</pre>")


async def cmd_x_queue(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    s = _ensure_settings()
    if not context.args:
        # default: never publish
        force = False
    else:
        force = context.args[0].lower() in {"publish", "--publish", "confirm"}

    await _send(update, "📥 Queuing drafts to Typefully (draft by default)…")
    try:
        opps = await _scan_async()
    except Exception as exc:  # noqa: BLE001
        await _send(update, f"❌ Scan failed: {html.escape(str(exc)[:200])}")
        return
    if not opps:
        await _send(update, "No opportunities; nothing to queue.")
        return
    bundle = generate_and_save(_db().paper_engine, opps, s)
    client = TypefullyClient(s)
    results = [client.queue_draft(d, force_publish=force) for d in bundle.drafts]
    ok = sum(1 for r in results if r.get("status") == "queued")
    skipped = sum(1 for r in results if r.get("status") == "skipped")
    err = sum(1 for r in results if r.get("status") == "error")
    await _send(
        update,
        f"Typefully: queued={ok}, skipped(no key)={skipped}, errors={err}. "
        f"Published={force and client.will_publish}.",
    )


async def cmd_x_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    s = _ensure_settings()
    text = (
        "<b>Content settings</b>\n"
        f"CONTENT_MODE: <code>{s.content_mode}</code>\n"
        f"TYPEFULLY_MODE: <code>{s.typefully_mode}</code>\n"
        f"Typefully API key: {'set' if s.get_typefully_key() else '<not set>'}\n"
        f"Auto-publish allowed: {s.content_mode == 'publish' and s.typefully_mode == 'publish'}"
    )
    await _send(update, text)


# ===========================================================================
# Pause / resume (scheduler only — never disarms mainnet)
# ===========================================================================
async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    PAUSED["value"] = True
    await _send(update, "⏸ Background scans paused. (Mainnet safety unchanged.)")


async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    PAUSED["value"] = False
    await _send(update, "▶️ Background scans resumed.")


# ===========================================================================
# Helpers
# ===========================================================================
async def _send(update: Update, text: str) -> None:
    """Send an HTML message, splitting very long texts into chunks."""
    MAX = 3800
    if update.effective_chat is None:
        return
    chunk = text
    while len(chunk) > MAX:
        cut = chunk.rfind("\n", 0, MAX)
        if cut == -1:
            cut = MAX
        await context_or_bot_send(update, chunk[:cut])
        chunk = chunk[cut:].lstrip("\n")
    await context_or_bot_send(update, chunk)


async def context_or_bot_send(update: Update, text: str) -> None:
    # update.message is set for command updates
    if update.message is not None:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML)
    else:
        # best-effort fallback
        await update.get_bot().send_message(update.effective_chat.id, text, parse_mode=ParseMode.HTML)


async def _scan_async():
    """Run the blocking scanner in a worker thread to avoid blocking the loop."""
    s = _ensure_settings()
    return await asyncio.to_thread(scan_opportunities, s)
