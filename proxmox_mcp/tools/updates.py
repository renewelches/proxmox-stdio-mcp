"""Package update tools for nodes, LXC containers, and QEMU VMs."""

import json

import anyio
from mcp.server.mcpserver import Context, MCPServer

from proxmox_mcp.auth import create_proxmox_client
from proxmox_mcp.confirm import READ, destructive, ensure_writable, mutating, require_confirmation
from proxmox_mcp.errors import handle_proxmox_error

ALLOWED_COMMANDS = ["apt-get update", "apt-get upgrade -y", "apt-get dist-upgrade -y"]


def _validate_command(command: str) -> None:
    """Ensure only whitelisted apt commands are executed."""
    normalized = " ".join(command.strip().split())
    if normalized not in ALLOWED_COMMANDS:
        raise ValueError(
            f"Command not allowed: '{command}'. "
            f"Only the following commands are permitted: {', '.join(ALLOWED_COMMANDS)}"
        )


def _guest_status(proxmox, node: str, vmid: int, kind: str):
    """Fetch name/status of a guest for the confirmation preview."""

    def _get():
        target = proxmox.nodes(node).lxc(vmid) if kind == "lxc" else proxmox.nodes(node).qemu(vmid)
        return target.status.current.get()

    return _get()


def register(mcp: MCPServer) -> None:
    """Register package update tools with the MCP server."""

    @mcp.tool(title="Update node package index", annotations=mutating(idempotent=True))
    @handle_proxmox_error('["perm", "/nodes/{node}", ["Sys.Modify"]]')
    def node_apt_update(node: str) -> str:
        """Update the package index on a Proxmox node (equivalent to 'apt-get update').

        WARNING: This modifies the package database on the node. Ensure you have
        proper authorization before running this.

        Args:
            node: The node name (e.g. "pve1")

        Returns the task UPID for tracking the operation.
        Permission required: Sys.Modify on /nodes/{node}
        """
        ensure_writable()
        proxmox = create_proxmox_client()
        upid = proxmox.nodes(node).apt.update.post()
        return json.dumps({"upid": upid, "action": "apt-update", "node": node})

    @mcp.tool(title="List node upgrades", annotations=READ)
    @handle_proxmox_error('["perm", "/nodes/{node}", ["Sys.Audit"]]')
    def node_apt_list_upgrades(node: str) -> str:
        """List available package upgrades on a Proxmox node.

        This only reads the currently cached index; it does not refresh it.
        Call node_apt_update or refresh_apt_index_all_nodes to refresh the index first.

        Args:
            node: The node name (e.g. "pve1")

        Returns a list of packages that can be upgraded.
        Permission required: Sys.Audit on /nodes/{node}
        """
        proxmox = create_proxmox_client()
        updates = proxmox.nodes(node).apt.update.get()
        return json.dumps(updates, indent=2)

    @mcp.tool(title="Refresh package index on all nodes", annotations=mutating(idempotent=True))
    @handle_proxmox_error('["perm", "/nodes/{node}", ["Sys.Modify"]]')
    def refresh_apt_index_all_nodes() -> str:
        """Refresh the apt package index on ALL nodes in the cluster (apt-get update).

        This does NOT install upgrades — it only refreshes each node's package
        index so subsequent calls to node_apt_list_upgrades return current data.

        WARNING: This will run 'apt-get update' on every node in the cluster.
        This is a cluster-wide operation. Make sure this is intentional.

        Returns task UPIDs for each node for tracking.
        Permission required: Sys.Modify on /nodes/{node} for each node
        """
        ensure_writable()
        proxmox = create_proxmox_client()
        nodes = proxmox.nodes.get()
        results = []
        for node_info in nodes:
            node_name = node_info["node"]
            upid = proxmox.nodes(node_name).apt.update.post()
            results.append({"node": node_name, "upid": upid, "action": "apt-update"})
        return json.dumps(results, indent=2)

    @mcp.tool(title="Update LXC packages", annotations=destructive(idempotent=False))
    @handle_proxmox_error('["perm", "/vms/{vmid}", ["VM.Console"]]')
    async def lxc_exec_update(
        node: str,
        vmid: int,
        ctx: Context,
        command: str = "apt-get update",
        confirm_token: str | None = None,
    ) -> str:
        """Execute a package update command inside an LXC container.

        WARNING: This executes a command inside the container. Only apt update/upgrade
        commands are allowed.

        Allowed commands:
        - "apt-get update"
        - "apt-get upgrade -y"
        - "apt-get dist-upgrade -y"

        Prerequisites: The LXC container must be running.

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            node: The node name (e.g. "pve1")
            vmid: The container ID (e.g. 100)
            command: The apt command to run (default: "apt-get update")

        Permission required: VM.Console on /vms/{vmid}
        """
        _validate_command(command)
        proxmox = create_proxmox_client()
        preview = {"node": node, "vmid": vmid, "type": "lxc", "effect": f"exec: {command}"}
        try:
            status = await anyio.to_thread.run_sync(_guest_status, proxmox, node, vmid, "lxc")
            preview["name"] = status.get("name")
            preview["status"] = status.get("status")
        except Exception:
            preview["name"] = None
            preview["status"] = "unknown"
        await require_confirmation(
            ctx,
            tool="lxc_exec_update",
            action=f"Run '{command}' inside LXC {vmid} on {node}",
            preview=preview,
            args={"node": node, "vmid": vmid, "command": command},
            confirm_token=confirm_token,
        )
        parts = command.split()
        result = await anyio.to_thread.run_sync(
            lambda: proxmox.nodes(node).lxc(vmid).exec.post(command=parts)
        )
        return json.dumps(
            {
                "action": "lxc-exec",
                "node": node,
                "vmid": vmid,
                "command": command,
                "result": result,
            },
            indent=2,
        )

    @mcp.tool(title="Update QEMU VM packages", annotations=destructive(idempotent=False))
    @handle_proxmox_error('["perm", "/vms/{vmid}", ["VM.Monitor"]]')
    async def vm_exec_update(
        node: str,
        vmid: int,
        ctx: Context,
        command: str = "apt-get update",
        confirm_token: str | None = None,
    ) -> str:
        """Execute a package update command inside a QEMU VM via the guest agent.

        WARNING: This executes a command inside the VM. Only apt update/upgrade
        commands are allowed.

        Allowed commands:
        - "apt-get update"
        - "apt-get upgrade -y"
        - "apt-get dist-upgrade -y"

        Prerequisites:
        - The VM must be running
        - The QEMU guest agent (qemu-guest-agent) must be installed and running inside the VM
        - The VM configuration must have the guest agent enabled (agent: 1)

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            node: The node name (e.g. "pve1")
            vmid: The VM ID (e.g. 100)
            command: The apt command to run (default: "apt-get update")

        Permission required: VM.Monitor on /vms/{vmid}
        """
        _validate_command(command)
        proxmox = create_proxmox_client()
        preview = {"node": node, "vmid": vmid, "type": "qemu", "effect": f"exec: {command}"}
        try:
            status = await anyio.to_thread.run_sync(_guest_status, proxmox, node, vmid, "qemu")
            preview["name"] = status.get("name")
            preview["status"] = status.get("status")
        except Exception:
            preview["name"] = None
            preview["status"] = "unknown"
        await require_confirmation(
            ctx,
            tool="vm_exec_update",
            action=f"Run '{command}' inside VM {vmid} on {node}",
            preview=preview,
            args={"node": node, "vmid": vmid, "command": command},
            confirm_token=confirm_token,
        )
        parts = command.split()
        result = await anyio.to_thread.run_sync(
            lambda: proxmox.nodes(node).qemu(vmid).agent.exec.post(command=parts)
        )
        return json.dumps(
            {
                "action": "vm-agent-exec",
                "node": node,
                "vmid": vmid,
                "command": command,
                "result": result,
            },
            indent=2,
        )
