"""Content-free ntfy alerts for pending mobile approvals."""

from __future__ import annotations

import logging
import os
import re
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx

logger = logging.getLogger("AZARK.Notifications.Ntfy")

_SAFE_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_SAFE_FINGERPRINT = re.compile(r"^[a-f0-9]{8}$")
_SAFE_TOPIC = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _mobile_action_url(console_url: str, approval_id: str) -> str | None:
    parts = urlsplit(console_url.strip())
    if (
        parts.scheme not in {"http", "https"}
        or not parts.netloc
        or parts.username
        or parts.password
        or "/file/" in parts.path.lower()
    ):
        return None

    query = urlencode((("tab", "overview"), ("approval", approval_id)))
    url = urlunsplit((parts.scheme, parts.netloc, parts.path or "/", query, ""))
    return None if "/file/" in url.lower() else url


async def notify_pending_approval(
    *,
    tier: str,
    mission_id: str,
    action_fingerprint: str,
) -> bool:
    """Send an allowlisted approval alert; return False when not configured."""
    ntfy_url = os.environ.get("AZARK_NTFY_URL", "").strip().rstrip("/")
    topic = os.environ.get("AZARK_NTFY_TOPIC", "").strip()
    if not ntfy_url or not topic:
        return False
    if tier not in {"Tier 2", "Tier 3"}:
        logger.warning("Skipping ntfy alert with unsupported approval tier")
        return False
    if not _SAFE_ID.fullmatch(mission_id) or not _SAFE_FINGERPRINT.fullmatch(action_fingerprint):
        logger.warning("Skipping ntfy alert with invalid approval identifiers")
        return False
    if not _SAFE_TOPIC.fullmatch(topic):
        logger.warning("Skipping ntfy alert with invalid topic")
        return False

    base = urlsplit(ntfy_url)
    if (
        base.scheme not in {"http", "https"}
        or not base.netloc
        or base.username
        or base.password
        or base.query
        or base.fragment
    ):
        logger.warning("Skipping ntfy alert with invalid service URL")
        return False
    console_url = _mobile_action_url(
        os.environ.get("AZARK_MOBILE_CONSOLE_URL", ""),
        mission_id,
    )
    if console_url is None:
        logger.warning("Skipping ntfy alert without a safe mobile console URL")
        return False

    endpoint = f"{ntfy_url}/{topic}"
    body = f"{tier} | mission_id: {mission_id} | action_fingerprint: {action_fingerprint}"
    headers = {
        "Content-Type": "text/plain; charset=utf-8",
        "Actions": f"view,Open approval,{console_url}",
    }
    token = os.environ.get("AZARK_NTFY_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        async with httpx.AsyncClient(timeout=2.0, follow_redirects=False, trust_env=False) as client:
            response = await client.post(endpoint, content=body, headers=headers)
            response.raise_for_status()
    except (httpx.HTTPError, OSError, ValueError) as exc:
        logger.warning("ntfy approval alert failed: %s", exc)
        return False
    return True


__all__ = ["notify_pending_approval"]
