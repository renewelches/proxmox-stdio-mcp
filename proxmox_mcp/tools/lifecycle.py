"""Guest power lifecycle tools for QEMU VMs and LXC containers."""

from typing import Literal

import anyio
from mcp.server.mcpserver import Context, MCPServer

from proxmox_mcp.auth import create_proxmox_client
from proxmox_mcp.confirm import destructive, ensure_writable, mutating, require_confirmation
from proxmox_mcp.errors import ProxmoxError, handle_proxmox_error
from proxmox_mcp.guests import guest_api, guest_preview, task_json

_PERM = '["perm", "/vms/{vmid}", ["VM.PowerMgmt"]]'

# Preview effect per action, and the label used in the confirmation action line.
_EFFECTS = {
    "stop": "hard stop (no clean shutdown, data loss possible)",
    "shutdown": "graceful shutdown",
    "suspend": "suspend (frozen until resumed)",
    "reboot": "reboot",
}
_ACTION_LABELS = {
    "stop": "Hard-stop",
    "shutdown": "Shut down",
    "suspend": "Suspend",
    "reboot": "Reboot",
}
_KIND_LABELS = {"qemu": "VM", "lxc": "LXC"}


def _validate_kind(kind: str) -> None:
    if kind not in ("qemu", "lxc"):
        raise ProxmoxError(f"Invalid guest kind {kind!r}: expected 'qemu' or 'lxc'")


def register(mcp: MCPServer) -> None:
    """Register lifecycle tools with the MCP server."""

    @mcp.tool(title="Power on guest", annotations=mutating(idempotent=True))
    @handle_proxmox_error(_PERM)
    def guest_power_on(
        node: str, vmid: int, kind: Literal["qemu", "lxc"], action: Literal["start", "resume"]
    ) -> str:
        """Power on a guest or resume a suspended one.

        Actions:
            start: power on a stopped guest
            resume: unfreeze a suspended guest (resume undoes suspend — the way back
                after a guest_power_off suspend)

        Non-destructive and idempotent: no confirmation required. Both actions are
        refused under PROXMOX_MCP_READ_ONLY.

        Args:
            node: The node name (e.g. "pve1")
            vmid: The VM/container ID (e.g. 100)
            kind: "qemu" or "lxc"
            action: "start" or "resume"

        Returns the task UPID for tracking the operation.
        Permission required: VM.PowerMgmt on /vms/{vmid}
        """
        _validate_kind(kind)
        if action not in ("start", "resume"):
            raise ProxmoxError(f"Invalid action {action!r}: expected 'start' or 'resume'")
        ensure_writable()
        proxmox = create_proxmox_client()
        target = guest_api(proxmox, node, kind, vmid)
        upid = target.status.start.post() if action == "start" else target.status.resume.post()
        return task_json(upid, action, kind, vmid, node)

    @mcp.tool(title="Power off, suspend or reboot guest", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_PERM)
    async def guest_power_off(
        node: str,
        vmid: int,
        kind: Literal["qemu", "lxc"],
        action: Literal["stop", "shutdown", "suspend", "reboot"],
        ctx: Context,
        timeout: int = 60,
        confirm_token: str | None = None,
    ) -> str:
        """Stop, shut down, suspend or reboot a guest.

        Actions (all destructive — each requires user confirmation):
            stop: hard stop (no clean shutdown, data loss possible)
            shutdown: graceful shutdown (timeout is seconds to wait before forcing stop)
            suspend: freeze the guest (resume undoes suspend via guest_power_on)
            reboot: reboot the guest (timeout is seconds to wait for shutdown before forcing)

        Args:
            node: The node name (e.g. "pve1")
            vmid: The VM/container ID (e.g. 100)
            kind: "qemu" or "lxc"
            action: "stop", "shutdown", "suspend" or "reboot"
            timeout: Seconds to wait before forcing stop (shutdown/reboot only, default: 60)

        Returns the task UPID for tracking the operation.
        Permission required: VM.PowerMgmt on /vms/{vmid}
        """
        _validate_kind(kind)
        if action not in _EFFECTS:
            raise ProxmoxError(f"Invalid action {action!r}: expected one of {', '.join(_EFFECTS)}")
        proxmox, preview = await guest_preview(node, vmid, kind, _EFFECTS[action])
        await require_confirmation(
            ctx,
            tool="guest_power_off",
            action=f"{_ACTION_LABELS[action]} {_KIND_LABELS[kind]} {vmid} on {node}",
            preview=preview,
            args={
                "node": node,
                "vmid": vmid,
                "kind": kind,
                "action": action,
                "timeout": timeout,
            },
            confirm_token=confirm_token,
        )
        target = guest_api(proxmox, node, kind, vmid)
        if action == "stop":
            upid = await anyio.to_thread.run_sync(lambda: target.status.stop.post())
        elif action == "shutdown":
            upid = await anyio.to_thread.run_sync(
                lambda: target.status.shutdown.post(timeout=timeout)
            )
        elif action == "suspend":
            upid = await anyio.to_thread.run_sync(lambda: target.status.suspend.post())
        else:
            upid = await anyio.to_thread.run_sync(
                lambda: target.status.reboot.post(timeout=timeout)
            )
        return task_json(upid, action, kind, vmid, node)
