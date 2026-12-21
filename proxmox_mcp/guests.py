"""Shared helpers for building confirmation previews for guest actions."""

from typing import Literal

import anyio
import requests
from proxmoxer import ProxmoxAPI
from proxmoxer.core import ResourceException

from proxmox_mcp.auth import create_proxmox_client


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
