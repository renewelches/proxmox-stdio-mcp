"""Shared helpers for guest (QEMU/LXC) actions."""

import json
from typing import Literal

import anyio
import requests
from proxmoxer import ProxmoxAPI
from proxmoxer.core import ResourceException

from proxmox_mcp.auth import create_proxmox_client
from proxmox_mcp.errors import ProxmoxError


async def guest_preview(
    node: str, vmid: int, kind: Literal["lxc", "qemu"], effect: str
) -> tuple[ProxmoxAPI, dict]:
    """Build a confirmation preview for a guest action.

    Runs client creation (which may do a network login) and the status GET in a
    single worker thread, so it never blocks the event loop.

    Returns the ProxmoxAPI client and the preview dict
    {node, vmid, type, effect, name, status}.
    """

    def _build():
        proxmox = create_proxmox_client()
        target = proxmox.nodes(node).lxc(vmid) if kind == "lxc" else proxmox.nodes(node).qemu(vmid)
        try:
            status = target.status.current.get()
            name, guest_status = status.get("name"), status.get("status")
        except (ResourceException, requests.RequestException):
            name, guest_status = None, "unknown"
        preview = {
            "node": node,
            "vmid": vmid,
            "type": kind,
            "effect": effect,
            "name": name,
            "status": guest_status,
        }
        return proxmox, preview

    return await anyio.to_thread.run_sync(_build)


def guest_api(proxmox: ProxmoxAPI, node: str, kind: str, vmid: int | str):
    """Return the proxmoxer resource for a guest (qemu or lxc)."""
    if kind == "lxc":
        return proxmox.nodes(node).lxc(vmid)
    if kind == "qemu":
        return proxmox.nodes(node).qemu(vmid)
    raise ProxmoxError(f"Unknown guest kind {kind!r}: expected 'qemu' or 'lxc'")


def task_json(upid, action: str, kind: str, vmid: int, node: str, **extra) -> str:
    """Return the UPID response shape used by the lifecycle tools."""
    return json.dumps(
        {"upid": upid, "action": action, "type": kind, "vmid": vmid, "node": node, **extra}
    )
