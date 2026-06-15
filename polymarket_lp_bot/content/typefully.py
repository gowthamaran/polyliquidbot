"""Typefully integration — DRAFT ONLY by default.

Typefully API: https://typefully.com/api

Hard rules:
  * Default mode is ``draft``. We never auto-publish.
  * Even in ``publish`` mode, a draft is created first and the caller must
    explicitly confirm. This module's :func:`queue_to_typefully` will refuse
    to publish unless ``force_publish=True`` *and* settings allow it.
  * The API key is read from settings and never logged.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import httpx

from ..config import Settings, get_settings
from ..logging_utils import get_logger
from ..models import ContentDraft

log = get_logger(__name__)

TYPEFULLY_API = "https://labs.typefully.com/api/v1"


class TypefullyClient:
    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        self.api_key = self.settings.get_typefully_key()
        self.timeout = self.settings.http_timeout_seconds

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    @property
    def will_publish(self) -> bool:
        """True only if both settings+mode permit publishing."""
        return self.settings.content_mode == "publish" and self.settings.typefully_mode == "publish"

    # ------------------------------------------------------------------
    def queue_draft(
        self,
        draft: ContentDraft,
        force_publish: bool = False,
    ) -> Dict[str, Any]:
        """Queue a single draft to Typefully.

        Without ``force_publish`` (and even with it, unless settings allow),
        this always creates an *unscheduled draft* — never a published thread.
        """
        if not self.enabled:
            log.info("typefully: no API key configured; skipping (local draft only)")
            return {"status": "skipped", "reason": "no_api_key"}

        publish = self.will_publish and force_publish
        payload: Dict[str, Any] = {
            "content": draft.body,
            "platform": "twitter",
            # Never auto-schedule unless explicitly publishing.
            "auto_retweet_enabled": False,
            "auto_plug_enabled": False,
        }
        if not publish:
            # Typefully treats absence of schedule_date as a draft.
            payload["schedule_type"] = "draft"

        log.info(
            "typefully: queueing draft (publish=%s, market=%r)",
            publish,
            draft.market_title[:40],
        )
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(
                    f"{TYPEFULLY_API}/drafts/",
                    json=payload,
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                        "X-API-KEY": self.api_key,
                    },
                )
                resp.raise_for_status()
                data: Any
                try:
                    data = resp.json()
                except Exception:  # noqa: BLE001
                    data = {"raw": resp.text}
                log.info("typefully: draft accepted (publish=%s)", publish)
                return {"status": "queued", "publish": publish, "response": data}
        except httpx.HTTPStatusError as exc:
            log.error("typefully HTTP %s: %s", exc.response.status_code, exc.response.text[:200])
            return {"status": "error", "reason": f"http_{exc.response.status_code}"}
        except Exception as exc:  # noqa: BLE001
            log.error("typefully request failed: %s", exc)
            return {"status": "error", "reason": str(exc)}


def queue_to_typefully(
    drafts: List[ContentDraft],
    settings: Optional[Settings] = None,
    force_publish: bool = False,
) -> List[Dict[str, Any]]:
    """Queue a list of drafts to Typefully. Returns per-draft results."""
    client = TypefullyClient(settings)
    return [client.queue_draft(d, force_publish=force_publish) for d in drafts]
