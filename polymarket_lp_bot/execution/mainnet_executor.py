"""Mainnet order execution via ``py_clob_client``.

This is the *only* module that constructs a signed order and posts it. It is
intentionally strict:

  * It can only be called for a specific armed approval id.
  * It builds a POST-ONLY GTC order.
  * It catches ``PolyApiException`` and stores the exact message in the DB.
  * If the error mentions "maker address not allowed", it tells the user to
    complete the Polymarket deposit wallet flow.
  * It disarms the executor after *every* attempt (success or failure).
"""

from __future__ import annotations

import json
from typing import Any, Dict, Optional

from ..config import Settings, get_settings, mask_value
from ..logging_utils import get_logger
from ..models import ApprovalStatus, MainnetApproval, Side
from .approvals import ApprovalStore, disarm, get_arm_state

log = get_logger(__name__)


# Raised only when config/wallet prerequisites are missing — never for CLOB API
# errors, which are captured and stored on the approval row.
class MainnetConfigError(RuntimeError):
    pass


class MainnetExecutor:
    """Builds + posts a single post-only GTC order for one armed approval."""

    def __init__(
        self,
        store: ApprovalStore,
        settings: Optional[Settings] = None,
    ) -> None:
        self.store = store
        self.settings = settings or get_settings()
        self._client: Any = None  # lazily built

    # ------------------------------------------------------------------
    # Preflight (no order, no side effects)
    # ------------------------------------------------------------------
    def preflight(self) -> Dict[str, Any]:
        """Validate config/wallet readiness. Never returns secrets."""
        checks: dict[str, Any] = {}
        checks["trading_mode"] = self.settings.trading_mode
        checks["mainnet_enabled"] = self.settings.mainnet_enabled
        checks["mainnet_manual_approval_only"] = self.settings.mainnet_manual_approval_only
        checks["signature_type"] = self.settings.polymarket_signature_type
        checks["chain_id"] = self.settings.chain_id
        checks["max_order_usdc"] = self.settings.max_order_usdc
        checks["max_total_capital_usdc"] = self.settings.max_total_capital_usdc
        checks["safe_default"] = self.settings.is_safe_default()

        problems: list[str] = []

        # SDK import
        try:
            import py_clob_client  # noqa: F401
            checks["sdk_import"] = "ok"
        except Exception as exc:  # noqa: BLE001
            checks["sdk_import"] = f"failed: {exc}"
            problems.append("py_clob_client not importable")

        # Private key
        pk = self.settings.get_private_key()
        if not pk:
            checks["private_key"] = "missing"
            problems.append("POLYMARKET_PRIVATE_KEY not set")
        else:
            checks["private_key"] = "set"

        # Funder
        funder = (self.settings.polymarket_funder or "").strip()
        if not funder:
            checks["funder"] = "missing"
            problems.append("POLYMARKET_FUNDER not set")
        elif not funder.lower().startswith("0x") or len(funder) != 42:
            checks["funder"] = "invalid"
            problems.append("POLYMARKET_FUNDER is not a valid 0x address")
        else:
            checks["funder"] = "set"

        # Signature type
        if self.settings.polymarket_signature_type not in (0, 1, 2):
            checks["signature_type"] = "invalid"
            problems.append("POLYMARKET_SIGNATURE_TYPE must be 0/1/2")
        else:
            checks["signature_type"] = "ok"

        # Masked preview
        checks["masked_signer"] = self.settings.masked_signer_preview()
        checks["masked_funder"] = mask_value(funder) if funder else "<empty>"

        checks["ok"] = not problems
        checks["problems"] = problems
        return checks

    # ------------------------------------------------------------------
    # Client construction
    # ------------------------------------------------------------------
    def _build_client(self) -> Any:
        """Create a ClobClient. Raises MainnetConfigError if misconfigured."""
        pk = self.settings.get_private_key()
        if not pk:
            raise MainnetConfigError("POLYMARKET_PRIVATE_KEY not set")
        funder = (self.settings.polymarket_funder or "").strip()
        if not funder or not funder.lower().startswith("0x") or len(funder) != 42:
            raise MainnetConfigError("POLYMARKET_FUNDER missing or invalid")

        from py_clob_client.client import ClobClient

        client = ClobClient(
            host=self.settings.clob_base_url,
            key=pk,
            chain_id=self.settings.chain_id,
            creds=None,
            signature_type=self.settings.polymarket_signature_type,
            funder=funder,
        )
        log.info(
            "clob client built (signer=%s funder=%s sig_type=%s)",
            self.settings.masked_signer_preview(),
            mask_value(funder),
            self.settings.polymarket_signature_type,
        )
        return client

    # ------------------------------------------------------------------
    # Approve + place order
    # ------------------------------------------------------------------
    def approve_and_place(self, approval_id: int) -> MainnetApproval:
        """Execute one armed approval: sign + post a post-only GTC order.

        Hard rules enforced before any SDK call:
          * must be armed for *this exact* approval id
          * approval row must exist and not already be approved/used
          * spend must not exceed cap
          * risky market / suspicious reward ⇒ refused
        Then: disarm() is called in a finally block regardless of outcome.
        """
        arm = get_arm_state()
        approval = self.store.get(approval_id)
        if approval is None:
            log.error("approve: approval id=%s not found", approval_id)
            # still disarm to be safe
            disarm()
            raise ValueError(f"approval {approval_id} not found")

        try:
            # 1) Arm check
            if not arm.is_armed_for(approval_id):
                msg = (
                    f"REFUSED: executor not armed for id={approval_id} "
                    f"(armed={arm.armed}, armed_id={arm.approval_id})"
                )
                log.warning(msg)
                self.store.record_result(
                    approval_id,
                    ApprovalStatus.REJECTED,
                    result="not_armed",
                    error_message=msg,
                )
                self.store.mark_status(approval_id, ApprovalStatus.REJECTED)
                return self.store.get(approval_id)  # type: ignore[return-value]

            # 2) Already used?
            if approval.status in (ApprovalStatus.APPROVED.value, ApprovalStatus.REJECTED.value):
                msg = f"REFUSED: approval {approval_id} already used (status={approval.status})"
                log.warning(msg)
                self.store.record_result(
                    approval_id,
                    ApprovalStatus.REJECTED,
                    result="already_used",
                    error_message=msg,
                )
                return self.store.get(approval_id)  # type: ignore[return-value]

            # 3) Spend cap
            spend_usdc = approval.price * approval.size_shares
            if spend_usdc > approval.max_order_usdc + 1e-6:
                msg = (
                    f"REFUSED: spend ${spend_usdc:.2f} exceeds cap "
                    f"${approval.max_order_usdc:.2f}"
                )
                log.warning(msg)
                self.store.record_result(
                    approval_id,
                    ApprovalStatus.REJECTED,
                    result="cap_exceeded",
                    error_message=msg,
                )
                self.store.mark_status(approval_id, ApprovalStatus.REJECTED)
                return self.store.get(approval_id)  # type: ignore[return-value]

            if approval.size_shares <= 0:
                msg = "REFUSED: size_shares is zero (allocation failed at preview)"
                log.warning(msg)
                self.store.record_result(
                    approval_id,
                    ApprovalStatus.REJECTED,
                    result="zero_size",
                    error_message=msg,
                )
                self.store.mark_status(approval_id, ApprovalStatus.REJECTED)
                return self.store.get(approval_id)  # type: ignore[return-value]

            # 4) Topic risk on the stored title
            from ..strategy.risk import is_topic_risky

            if is_topic_risky(approval.market_title, self.settings):
                msg = "REFUSED: market title is on the risk keyword blocklist"
                log.warning(msg)
                self.store.record_result(
                    approval_id,
                    ApprovalStatus.REJECTED,
                    result="topic_risky",
                    error_message=msg,
                )
                self.store.mark_status(approval_id, ApprovalStatus.REJECTED)
                return self.store.get(approval_id)  # type: ignore[return-value]

            # 5) Actually place the order.
            return self._place_order(approval)
        finally:
            # ALWAYS disarm after any attempt.
            disarm()

    # ------------------------------------------------------------------
    def _place_order(self, approval: MainnetApproval) -> MainnetApproval:
        """Build the signed order and post it. Captures all SDK errors."""
        from py_clob_client.clob_types import OrderArgs

        side_str = approval.side.upper()
        side_enum: Any
        try:
            from py_clob_client.order_builder.constants import BUY, SELL

            side_enum = BUY if side_str == "BUY" else SELL
        except Exception:  # noqa: BLE001
            # Some SDK versions expose Side differently; fall back to string.
            side_enum = side_str

        try:
            client = self._build_client()
        except MainnetConfigError as exc:
            log.error("config error before order: %s", exc)
            self.store.record_result(
                approval.id,
                ApprovalStatus.ERROR,
                result="config_error",
                error_message=str(exc),
            )
            self.store.mark_status(approval.id, ApprovalStatus.ERROR)
            return self.store.get(approval.id)  # type: ignore[return-value]

        log.warning(
            "PLACING MAINNET ORDER id=%s token=%s side=%s price=%.4f size=%.2f",
            approval.id,
            approval.token_id,
            side_str,
            approval.price,
            approval.size_shares,
        )

        try:
            order_args = OrderArgs(
                token_id=approval.token_id,
                price=approval.price,
                size=approval.size_shares,
                side=side_enum,
            )
            signed = client.create_order(order_args)
            resp = client.post_order(signed, orderType="GTC", post_only=True)
            resp_dict = _response_to_dict(resp)
            log.info("mainnet order posted: %s", json.dumps(resp_dict)[:500])
            self.store.record_result(
                approval.id,
                ApprovalStatus.APPROVED,
                result="order_posted",
                order_response=resp_dict,
            )
            return self.store.get(approval.id)  # type: ignore[return-value]

        except Exception as exc:  # noqa: BLE001  — we must capture everything
            err_msg = str(exc)
            err_type = type(exc).__name__
            # py_clob_client exposes PolyApiException; check by name to stay
            # version-tolerant.
            hint = ""
            low = err_msg.lower()
            if "maker address not allowed" in low or "deposit wallet" in low:
                hint = (
                    " | HINT: 'maker address not allowed' usually means the "
                    "signer is not your Polymarket deposit/proxy wallet. "
                    "Complete the Polymarket deposit wallet flow, set "
                    "POLYMARKET_FUNDER to your proxy wallet, and use "
                    "SIGNATURE_TYPE=2."
                )
            full = f"{err_type}: {err_msg}{hint}"
            log.error("mainnet order FAILED id=%s: %s", approval.id, full)
            self.store.record_result(
                approval.id,
                ApprovalStatus.ERROR,
                result="order_failed",
                error_message=full,
            )
            self.store.mark_status(approval.id, ApprovalStatus.ERROR)
            return self.store.get(approval.id)  # type: ignore[return-value]


def _response_to_dict(resp: Any) -> Dict[str, Any]:
    """Best-effort normalize a CLOB post_order response into a JSON-safe dict."""
    if resp is None:
        return {"raw": None}
    if isinstance(resp, dict):
        return resp
    # Many SDK responses are dataclasses/pydantic; try common serializers.
    for attr in ("model_dump", "dict", "to_dict"):
        fn = getattr(resp, attr, None)
        if callable(fn):
            try:
                out = fn()
                if isinstance(out, dict):
                    return out
            except Exception:  # noqa: BLE001
                pass
    try:
        return json.loads(json.dumps(resp, default=str))
    except Exception:  # noqa: BLE001
        return {"raw": str(resp)}
