"""Confirmation guard for destructive tools.

Destructive tools (delete, rollback, restore, stop, reboot, migrate, config/
disk/network/firewall/storage/ACL changes, and every generic api_call) may only
run behind this guard. The guard asks the client via elicitation when the
client supports it; otherwise it uses a one-time confirm token bound to the
tool and its arguments.
"""

import hashlib
import json
import os
import secrets
import time
from typing import Any

from mcp.server.mcpserver import Context
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from proxmox_mcp.errors import ProxmoxError

_TTL_SECONDS = 120.0
_PENDING: dict[str, tuple[str, float]] = {}


class _Confirm(BaseModel):
    confirm: bool = Field(description="Set true to proceed")


def read_only_enabled() -> bool:
    """True when PROXMOX_MCP_READ_ONLY is set to a truthy value."""
    value = os.environ.get("PROXMOX_MCP_READ_ONLY", "").strip().lower()
    return value in ("true", "1", "yes")


def ensure_writable() -> None:
    """Refuse mutating work when PROXMOX_MCP_READ_ONLY is set."""
    if read_only_enabled():
        raise ProxmoxError("PROXMOX_MCP_READ_ONLY is set; refusing to run a mutating tool.")


def _fingerprint(tool: str, args: dict[str, Any]) -> str:
    payload = json.dumps({"tool": tool, "args": args}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def _purge_expired() -> None:
    now = time.monotonic()
    for token, (_, expires_at) in list(_PENDING.items()):
        if expires_at <= now:
            del _PENDING[token]


async def require_confirmation(
    ctx: Context,
    *,
    tool: str,
    action: str,
    preview: dict[str, Any],
    args: dict[str, Any],
    confirm_token: str | None,
) -> None:
    """Guard a destructive tool call. Raises ProxmoxError to stop the action.

    Args:
        ctx: The request context (injected by the SDK).
        tool: The tool name, bound into the one-time token.
        action: Human-readable action, e.g. "Hard-stop VM 101 on pve1".
        preview: Preview of what will happen. Never include secrets.
        args: The real arguments of the call (no ctx, no confirm_token).
        confirm_token: Token from a previous CONFIRMATION REQUIRED response.
    """
    ensure_writable()

    caps = ctx.client_capabilities
    if caps is not None and caps.elicitation is not None:
        result = await ctx.elicit(
            message=f"{action}\n\n{json.dumps(preview, indent=2)}\n\nProceed?",
            schema=_Confirm,
        )
        if result.action == "accept" and result.data.confirm is True:
            return
        raise ProxmoxError(f"Cancelled: the user did not confirm '{action}'. Nothing was changed.")

    _purge_expired()
    if confirm_token is None:
        token = secrets.token_urlsafe(16)
        _PENDING[token] = (_fingerprint(tool, args), time.monotonic() + _TTL_SECONDS)
        raise ProxmoxError(
            f"CONFIRMATION REQUIRED: {action}\n\n"
            f"{json.dumps(preview, indent=2)}\n\n"
            f"confirm_token='{token}'\n\n"
            f"Show this preview to the user and ask them to confirm. Only after the user "
            f"explicitly agrees, call {tool} again with the same arguments and "
            f"confirm_token='{token}'. Never confirm on the user's behalf. "
            f"The token expires in 120 seconds and works once."
        )

    entry = _PENDING.pop(confirm_token, None)
    if entry is None:
        raise ProxmoxError(
            "Invalid or expired confirm_token. "
            "Call again without confirm_token to get a new preview."
        )
    fingerprint, _ = entry
    if fingerprint != _fingerprint(tool, args):
        raise ProxmoxError(
            "confirm_token does not match these arguments. The token is consumed; "
            "call again without confirm_token to get a new preview."
        )


READ = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)


def mutating(idempotent: bool) -> ToolAnnotations:
    """Annotations for a non-destructive mutation."""
    return ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=idempotent,
        open_world_hint=True,
    )


def destructive(idempotent: bool) -> ToolAnnotations:
    """Annotations for a destructive mutation."""
    return ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=idempotent,
        open_world_hint=True,
    )
