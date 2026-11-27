"""Invitation registration and device revocation for the hosted AnkiMCP relay."""
from __future__ import annotations

import logging
import platform
from urllib.parse import urlparse

import httpx

from ..credentials import Credentials

logger = logging.getLogger(__name__)


def _http_origin(ws_url: str) -> str:
    parsed = urlparse(ws_url)
    if parsed.scheme not in ("ws", "wss") or not parsed.netloc:
        raise ValueError("The relay URL must be a valid wss:// URL")
    scheme = "https" if parsed.scheme == "wss" else "http"
    return f"{scheme}://{parsed.netloc}"


def register_with_invitation(ws_url: str, invitation_code: str, username: str) -> Credentials:
    """Redeem a one-time invitation and return device credentials.

    This is called from a Qt worker thread; it must not run on Anki's UI thread.
    """
    endpoint = _http_origin(ws_url) + "/api/register"
    payload = {
        "invitation_code": invitation_code.strip().upper(),
        "preferred_username": username.strip().lower(),
        "device_name": f"Anki Desktop ({platform.system()})",
    }
    try:
        with httpx.Client(timeout=20.0, follow_redirects=False) as client:
            response = client.post(endpoint, json=payload)
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Could not reach the AnkiMCP registration service: {exc}") from exc

    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError(f"Registration service returned an invalid response (HTTP {response.status_code}).") from exc

    if response.status_code not in (200, 201):
        error = data.get("error", "registration_failed") if isinstance(data, dict) else "registration_failed"
        messages = {
            "invitation_invalid_or_used": "That invitation code is invalid, expired or has already been used.",
            "invitation_already_used": "That invitation has already been redeemed. Ask for a new invitation.",
            "invalid_invitation": "The invitation code format is invalid.",
            "invalid_username": "Use 3–32 characters: lowercase letters, numbers, hyphens or underscores. Start with a letter or number.",
            "username_taken": "That username is already taken. Choose another one.",
            "invitation_username_locked": "This invitation has a username assigned by the administrator.",
        }
        raise RuntimeError(messages.get(error, f"Registration failed: {error} (HTTP {response.status_code})."))

    try:
        user = dict(data["user"])
        user["mcp_url"] = str(data["mcp_url"])
        user["connection_code"] = str(data["connection_code"])
        return Credentials(
            access_token=str(data["access_token"]),
            refresh_token=str(data["refresh_token"]),
            expires_at=str(data["expires_at"]),
            user=user,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Registration response was missing required account details.") from exc


def revoke_device(ws_url: str, device_token: str) -> bool:
    """Best-effort server-side revocation before local logout."""
    endpoint = _http_origin(ws_url) + "/api/device/revoke"
    try:
        with httpx.Client(timeout=8.0, follow_redirects=False) as client:
            response = client.post(endpoint, headers={"Authorization": f"Bearer {device_token}"})
        return response.status_code == 200
    except httpx.HTTPError as exc:
        logger.warning("Could not revoke hosted AnkiMCP device before logout: %s", exc)
        return False


def request_new_pairing_code(ws_url: str, device_token: str) -> dict:
    """Generate a new one-time-ish MCP client pairing code."""
    endpoint = _http_origin(ws_url) + "/api/pairing-code"
    with httpx.Client(timeout=12.0, follow_redirects=False) as client:
        response = client.post(endpoint, headers={"Authorization": f"Bearer {device_token}"})
    if response.status_code != 200:
        raise RuntimeError(f"Could not create a connection code (HTTP {response.status_code}).")
    return response.json()
