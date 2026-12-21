"""Lifecycle management tools for LXC containers and QEMU VMs."""

import json

import anyio
from mcp.server.mcpserver import Context, MCPServer

from proxmox_mcp.auth import create_proxmox_client
from proxmox_mcp.confirm import destructive, ensure_writable, mutating, require_confirmation
from proxmox_mcp.errors import handle_proxmox_error


def _guest_status(proxmox, node: str, vmid: int, kind: str):
    """Fetch name/status of a guest for the confirmation preview."""

    def _get():
        target = proxmox.nodes(node).lxc(vmid) if kind == "lxc" else proxmox.nodes(node).qemu(vmid)
        return target.status.current.get()

    return _get()


def register(mcp: MCPServer) -> None:
    """Register lifecycle tools with the MCP server."""

    @mcp.tool(title="Start LXC container", annotations=mutating(idempotent=True))
    @handle_proxmox_error('["perm", "/vms/{vmid}", ["VM.PowerMgmt"]]')
    def lxc_start(node: str, vmid: int) -> str:
        """Start an LXC container.

        WARNING: This will start the container. Make sure this is intentional.

        Args:
            node: The node name (e.g. "pve1")
            vmid: The container ID (e.g. 100)

        Returns the task UPID for tracking the operation.
        Permission required: VM.PowerMgmt on /vms/{vmid}
        """
        ensure_writable()
        proxmox = create_proxmox_client()
        upid = proxmox.nodes(node).lxc(vmid).status.start.post()
        return json.dumps(
            {"upid": upid, "action": "start", "type": "lxc", "vmid": vmid, "node": node}
        )

    @mcp.tool(title="Stop LXC container", annotations=destructive(idempotent=True))
    @handle_proxmox_error('["perm", "/vms/{vmid}", ["VM.PowerMgmt"]]')
    async def lxc_stop(node: str, vmid: int, ctx: Context, confirm_token: str | None = None) -> str:
        """Stop an LXC container immediately (hard stop).

        WARNING: This performs a hard stop. The container will be killed immediately
        without a clean shutdown. Data loss may occur. Consider using lxc_shutdown
        for a graceful shutdown instead.

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            node: The node name (e.g. "pve1")
            vmid: The container ID (e.g. 100)

        Returns the task UPID for tracking the operation.
        Permission required: VM.PowerMgmt on /vms/{vmid}
        """
        proxmox = create_proxmox_client()
        preview = {"node": node, "vmid": vmid, "type": "lxc", "effect": "hard stop"}
        try:
            status = await anyio.to_thread.run_sync(_guest_status, proxmox, node, vmid, "lxc")
            preview["name"] = status.get("name")
            preview["status"] = status.get("status")
        except Exception:
            preview["name"] = None
            preview["status"] = "unknown"
        await require_confirmation(
            ctx,
            tool="lxc_stop",
            action=f"Hard-stop LXC {vmid} on {node}",
            preview=preview,
            args={"node": node, "vmid": vmid},
            confirm_token=confirm_token,
        )
        upid = await anyio.to_thread.run_sync(
            lambda: proxmox.nodes(node).lxc(vmid).status.stop.post()
        )
        return json.dumps(
            {"upid": upid, "action": "stop", "type": "lxc", "vmid": vmid, "node": node}
        )

    @mcp.tool(title="Shut down LXC container", annotations=destructive(idempotent=True))
    @handle_proxmox_error('["perm", "/vms/{vmid}", ["VM.PowerMgmt"]]')
    async def lxc_shutdown(
        node: str, vmid: int, ctx: Context, timeout: int = 60, confirm_token: str | None = None
    ) -> str:
        """Gracefully shut down an LXC container.

        Sends a shutdown signal and waits for the container to stop cleanly.

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            node: The node name (e.g. "pve1")
            vmid: The container ID (e.g. 100)
            timeout: Seconds to wait before forcing stop (default: 60)

        Returns the task UPID for tracking the operation.
        Permission required: VM.PowerMgmt on /vms/{vmid}
        """
        proxmox = create_proxmox_client()
        preview = {"node": node, "vmid": vmid, "type": "lxc", "effect": "graceful shutdown"}
        try:
            status = await anyio.to_thread.run_sync(_guest_status, proxmox, node, vmid, "lxc")
            preview["name"] = status.get("name")
            preview["status"] = status.get("status")
        except Exception:
            preview["name"] = None
            preview["status"] = "unknown"
        await require_confirmation(
            ctx,
            tool="lxc_shutdown",
            action=f"Shut down LXC {vmid} on {node}",
            preview=preview,
            args={"node": node, "vmid": vmid, "timeout": timeout},
            confirm_token=confirm_token,
        )
        upid = await anyio.to_thread.run_sync(
            lambda: proxmox.nodes(node).lxc(vmid).status.shutdown.post(timeout=timeout)
        )
        return json.dumps(
            {
                "upid": upid,
                "action": "shutdown",
                "type": "lxc",
                "vmid": vmid,
                "node": node,
            }
        )

    @mcp.tool(title="Suspend LXC container", annotations=destructive(idempotent=True))
    @handle_proxmox_error('["perm", "/vms/{vmid}", ["VM.PowerMgmt"]]')
    async def lxc_suspend(
        node: str, vmid: int, ctx: Context, confirm_token: str | None = None
    ) -> str:
        """Suspend (freeze) an LXC container.

        WARNING: The container processes will be frozen. Use lxc_resume to unfreeze.

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            node: The node name (e.g. "pve1")
            vmid: The container ID (e.g. 100)

        Returns the task UPID for tracking the operation.
        Permission required: VM.PowerMgmt on /vms/{vmid}
        """
        proxmox = create_proxmox_client()
        preview = {"node": node, "vmid": vmid, "type": "lxc", "effect": "suspend (freeze)"}
        try:
            status = await anyio.to_thread.run_sync(_guest_status, proxmox, node, vmid, "lxc")
            preview["name"] = status.get("name")
            preview["status"] = status.get("status")
        except Exception:
            preview["name"] = None
            preview["status"] = "unknown"
        await require_confirmation(
            ctx,
            tool="lxc_suspend",
            action=f"Suspend LXC {vmid} on {node}",
            preview=preview,
            args={"node": node, "vmid": vmid},
            confirm_token=confirm_token,
        )
        upid = await anyio.to_thread.run_sync(
            lambda: proxmox.nodes(node).lxc(vmid).status.suspend.post()
        )
        return json.dumps(
            {"upid": upid, "action": "suspend", "type": "lxc", "vmid": vmid, "node": node}
        )

    @mcp.tool(title="Resume LXC container", annotations=mutating(idempotent=True))
    @handle_proxmox_error('["perm", "/vms/{vmid}", ["VM.PowerMgmt"]]')
    def lxc_resume(node: str, vmid: int) -> str:
        """Resume a suspended LXC container.

        Args:
            node: The node name (e.g. "pve1")
            vmid: The container ID (e.g. 100)

        Returns the task UPID for tracking the operation.
        Permission required: VM.PowerMgmt on /vms/{vmid}
        """
        ensure_writable()
        proxmox = create_proxmox_client()
        upid = proxmox.nodes(node).lxc(vmid).status.resume.post()
        return json.dumps(
            {"upid": upid, "action": "resume", "type": "lxc", "vmid": vmid, "node": node}
        )

    @mcp.tool(title="Reboot LXC container", annotations=destructive(idempotent=False))
    @handle_proxmox_error('["perm", "/vms/{vmid}", ["VM.PowerMgmt"]]')
    async def lxc_reboot(
        node: str, vmid: int, ctx: Context, timeout: int = 60, confirm_token: str | None = None
    ) -> str:
        """Reboot an LXC container.

        Performs a graceful reboot of the container.

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            node: The node name (e.g. "pve1")
            vmid: The container ID (e.g. 100)
            timeout: Seconds to wait for shutdown before forcing (default: 60)

        Returns the task UPID for tracking the operation.
        Permission required: VM.PowerMgmt on /vms/{vmid}
        """
        proxmox = create_proxmox_client()
        preview = {"node": node, "vmid": vmid, "type": "lxc", "effect": "reboot"}
        try:
            status = await anyio.to_thread.run_sync(_guest_status, proxmox, node, vmid, "lxc")
            preview["name"] = status.get("name")
            preview["status"] = status.get("status")
        except Exception:
            preview["name"] = None
            preview["status"] = "unknown"
        await require_confirmation(
            ctx,
            tool="lxc_reboot",
            action=f"Reboot LXC {vmid} on {node}",
            preview=preview,
            args={"node": node, "vmid": vmid, "timeout": timeout},
            confirm_token=confirm_token,
        )
        upid = await anyio.to_thread.run_sync(
            lambda: proxmox.nodes(node).lxc(vmid).status.reboot.post(timeout=timeout)
        )
        return json.dumps(
            {
                "upid": upid,
                "action": "reboot",
                "type": "lxc",
                "vmid": vmid,
                "node": node,
            }
        )

    # --- QEMU VM lifecycle tools ---

    @mcp.tool(title="Start QEMU VM", annotations=mutating(idempotent=True))
    @handle_proxmox_error('["perm", "/vms/{vmid}", ["VM.PowerMgmt"]]')
    def vm_start(node: str, vmid: int) -> str:
        """Start a QEMU virtual machine.

        WARNING: This will start the VM. Make sure this is intentional.

        Args:
            node: The node name (e.g. "pve1")
            vmid: The VM ID (e.g. 100)

        Returns the task UPID for tracking the operation.
        Permission required: VM.PowerMgmt on /vms/{vmid}
        """
        ensure_writable()
        proxmox = create_proxmox_client()
        upid = proxmox.nodes(node).qemu(vmid).status.start.post()
        return json.dumps(
            {
                "upid": upid,
                "action": "start",
                "type": "qemu",
                "vmid": vmid,
                "node": node,
            }
        )

    @mcp.tool(title="Stop QEMU VM", annotations=destructive(idempotent=True))
    @handle_proxmox_error('["perm", "/vms/{vmid}", ["VM.PowerMgmt"]]')
    async def vm_stop(node: str, vmid: int, ctx: Context, confirm_token: str | None = None) -> str:
        """Stop a QEMU VM immediately (hard stop).

        WARNING: This performs a hard stop equivalent to pulling the power cord.
        Data loss may occur. Consider using vm_shutdown for a graceful shutdown instead.

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            node: The node name (e.g. "pve1")
            vmid: The VM ID (e.g. 100)

        Returns the task UPID for tracking the operation.
        Permission required: VM.PowerMgmt on /vms/{vmid}
        """
        proxmox = create_proxmox_client()
        preview = {"node": node, "vmid": vmid, "type": "qemu", "effect": "hard stop"}
        try:
            status = await anyio.to_thread.run_sync(_guest_status, proxmox, node, vmid, "qemu")
            preview["name"] = status.get("name")
            preview["status"] = status.get("status")
        except Exception:
            preview["name"] = None
            preview["status"] = "unknown"
        await require_confirmation(
            ctx,
            tool="vm_stop",
            action=f"Hard-stop VM {vmid} on {node}",
            preview=preview,
            args={"node": node, "vmid": vmid},
            confirm_token=confirm_token,
        )
        upid = await anyio.to_thread.run_sync(
            lambda: proxmox.nodes(node).qemu(vmid).status.stop.post()
        )
        return json.dumps(
            {"upid": upid, "action": "stop", "type": "qemu", "vmid": vmid, "node": node}
        )

    @mcp.tool(title="Shut down QEMU VM", annotations=destructive(idempotent=True))
    @handle_proxmox_error('["perm", "/vms/{vmid}", ["VM.PowerMgmt"]]')
    async def vm_shutdown(
        node: str, vmid: int, ctx: Context, timeout: int = 60, confirm_token: str | None = None
    ) -> str:
        """Gracefully shut down a QEMU virtual machine.

        Sends an ACPI shutdown signal via the QEMU guest agent or ACPI.

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            node: The node name (e.g. "pve1")
            vmid: The VM ID (e.g. 100)
            timeout: Seconds to wait before forcing stop (default: 60)

        Returns the task UPID for tracking the operation.
        Permission required: VM.PowerMgmt on /vms/{vmid}
        """
        proxmox = create_proxmox_client()
        preview = {"node": node, "vmid": vmid, "type": "qemu", "effect": "graceful shutdown"}
        try:
            status = await anyio.to_thread.run_sync(_guest_status, proxmox, node, vmid, "qemu")
            preview["name"] = status.get("name")
            preview["status"] = status.get("status")
        except Exception:
            preview["name"] = None
            preview["status"] = "unknown"
        await require_confirmation(
            ctx,
            tool="vm_shutdown",
            action=f"Shut down VM {vmid} on {node}",
            preview=preview,
            args={"node": node, "vmid": vmid, "timeout": timeout},
            confirm_token=confirm_token,
        )
        upid = await anyio.to_thread.run_sync(
            lambda: proxmox.nodes(node).qemu(vmid).status.shutdown.post(timeout=timeout)
        )
        return json.dumps(
            {
                "upid": upid,
                "action": "shutdown",
                "type": "qemu",
                "vmid": vmid,
                "node": node,
            }
        )

    @mcp.tool(title="Suspend QEMU VM", annotations=destructive(idempotent=True))
    @handle_proxmox_error('["perm", "/vms/{vmid}", ["VM.PowerMgmt"]]')
    async def vm_suspend(
        node: str, vmid: int, ctx: Context, confirm_token: str | None = None
    ) -> str:
        """Suspend a QEMU virtual machine.

        WARNING: The VM state will be paused. Use vm_resume to continue execution.

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            node: The node name (e.g. "pve1")
            vmid: The VM ID (e.g. 100)

        Returns the task UPID for tracking the operation.
        Permission required: VM.PowerMgmt on /vms/{vmid}
        """
        proxmox = create_proxmox_client()
        preview = {"node": node, "vmid": vmid, "type": "qemu", "effect": "suspend (freeze)"}
        try:
            status = await anyio.to_thread.run_sync(_guest_status, proxmox, node, vmid, "qemu")
            preview["name"] = status.get("name")
            preview["status"] = status.get("status")
        except Exception:
            preview["name"] = None
            preview["status"] = "unknown"
        await require_confirmation(
            ctx,
            tool="vm_suspend",
            action=f"Suspend VM {vmid} on {node}",
            preview=preview,
            args={"node": node, "vmid": vmid},
            confirm_token=confirm_token,
        )
        upid = await anyio.to_thread.run_sync(
            lambda: proxmox.nodes(node).qemu(vmid).status.suspend.post()
        )
        return json.dumps(
            {
                "upid": upid,
                "action": "suspend",
                "type": "qemu",
                "vmid": vmid,
                "node": node,
            }
        )

    @mcp.tool(title="Resume QEMU VM", annotations=mutating(idempotent=True))
    @handle_proxmox_error('["perm", "/vms/{vmid}", ["VM.PowerMgmt"]]')
    def vm_resume(node: str, vmid: int) -> str:
        """Resume a suspended QEMU virtual machine.

        Args:
            node: The node name (e.g. "pve1")
            vmid: The VM ID (e.g. 100)

        Returns the task UPID for tracking the operation.
        Permission required: VM.PowerMgmt on /vms/{vmid}
        """
        ensure_writable()
        proxmox = create_proxmox_client()
        upid = proxmox.nodes(node).qemu(vmid).status.resume.post()
        return json.dumps(
            {
                "upid": upid,
                "action": "resume",
                "type": "qemu",
                "vmid": vmid,
                "node": node,
            }
        )

    @mcp.tool(title="Reboot QEMU VM", annotations=destructive(idempotent=False))
    @handle_proxmox_error('["perm", "/vms/{vmid}", ["VM.PowerMgmt"]]')
    async def vm_reboot(
        node: str, vmid: int, ctx: Context, timeout: int = 60, confirm_token: str | None = None
    ) -> str:
        """Reboot a QEMU virtual machine.

        Performs a graceful reboot via ACPI.

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            node: The node name (e.g. "pve1")
            vmid: The VM ID (e.g. 100)
            timeout: Seconds to wait for shutdown before forcing (default: 60)

        Returns the task UPID for tracking the operation.
        Permission required: VM.PowerMgmt on /vms/{vmid}
        """
        proxmox = create_proxmox_client()
        preview = {"node": node, "vmid": vmid, "type": "qemu", "effect": "reboot"}
        try:
            status = await anyio.to_thread.run_sync(_guest_status, proxmox, node, vmid, "qemu")
            preview["name"] = status.get("name")
            preview["status"] = status.get("status")
        except Exception:
            preview["name"] = None
            preview["status"] = "unknown"
        await require_confirmation(
            ctx,
            tool="vm_reboot",
            action=f"Reboot VM {vmid} on {node}",
            preview=preview,
            args={"node": node, "vmid": vmid, "timeout": timeout},
            confirm_token=confirm_token,
        )
        upid = await anyio.to_thread.run_sync(
            lambda: proxmox.nodes(node).qemu(vmid).status.reboot.post(timeout=timeout)
        )
        return json.dumps(
            {
                "upid": upid,
                "action": "reboot",
                "type": "qemu",
                "vmid": vmid,
                "node": node,
            }
        )
