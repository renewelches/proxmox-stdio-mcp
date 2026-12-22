"""Guest basic read resources (status, config, lists) for QEMU VMs and LXC containers."""

import json

from mcp.server.mcpserver import MCPServer

from proxmox_mcp.auth import create_proxmox_client
from proxmox_mcp.confirm import READ
from proxmox_mcp.errors import ProxmoxError, handle_proxmox_error
from proxmox_mcp.formatting import format_response
from proxmox_mcp.guests import guest_api

_VMS_AUDIT = '["perm", "/vms/{vmid}", ["VM.Audit"]]'
_CLUSTER_AUDIT = '["perm", "/", ["VM.Audit"]]'


def _validate_kind(kind: str) -> str:
    if kind not in ("qemu", "lxc"):
        raise ProxmoxError(f"Invalid guest kind {kind!r}: expected 'qemu' or 'lxc'")
    return kind


def register(mcp: MCPServer) -> None:
    """Register the guest basic read resources with the MCP server."""

    @mcp.tool(title="Get guest status", annotations=READ)
    @mcp.resource("proxmox://nodes/{node}/{kind}/{vmid}/status")
    @handle_proxmox_error(_VMS_AUDIT)
    def get_guest_status(node: str, kind: str, vmid: str) -> str:
        """Current status of a QEMU VM or LXC container.

        Args:
            node: The node name (e.g. "pve1")
            kind: "qemu" or "lxc"
            vmid: The VM/container ID (e.g. 100)

        Returns the status including CPU, memory, network, and disk usage.
        Permission required: VM.Audit on /vms/{vmid}
        """
        _validate_kind(kind)
        proxmox = create_proxmox_client()
        status = guest_api(proxmox, node, kind, vmid).status.current.get()
        return json.dumps(format_response(status), indent=2)

    @mcp.tool(title="Get guest config", annotations=READ)
    @mcp.resource("proxmox://nodes/{node}/{kind}/{vmid}/config")
    @handle_proxmox_error(_VMS_AUDIT)
    def get_guest_config(node: str, kind: str, vmid: str) -> str:
        """Full configuration of a QEMU VM or LXC container.

        CPU, memory, storage, network settings.

        Args:
            node: The node name (e.g. "pve1")
            kind: "qemu" or "lxc"
            vmid: The VM/container ID (e.g. 100)

        Returns the guest's configuration as JSON.
        Permission required: VM.Audit on /vms/{vmid}
        """
        _validate_kind(kind)
        proxmox = create_proxmox_client()
        config = guest_api(proxmox, node, kind, vmid).config.get()
        return json.dumps(format_response(config), indent=2)

    @mcp.tool(title="List node guests", annotations=READ)
    @mcp.resource("proxmox://nodes/{node}/guests/{kind}")
    @handle_proxmox_error(_VMS_AUDIT)
    def get_node_guests(node: str, kind: str) -> str:
        """List all QEMU VMs or LXC containers on a specific node with status and resource usage.

        Args:
            node: The node name (e.g. "pve1")
            kind: "qemu" or "lxc"

        Returns a JSON list of guests.
        Permission required: VM.Audit on /vms/{vmid}
        """
        _validate_kind(kind)
        proxmox = create_proxmox_client()
        target = proxmox.nodes(node).qemu if kind == "qemu" else proxmox.nodes(node).lxc
        data = target.get()
        return json.dumps(format_response(data), indent=2)

    @mcp.tool(title="List all guests", annotations=READ)
    @mcp.resource("proxmox://guests/{kind}")
    @handle_proxmox_error(_CLUSTER_AUDIT)
    def get_all_guests(kind: str) -> str:
        """All QEMU VMs or LXC containers from all nodes in the cluster, grouped by node.

        Args:
            kind: "qemu" or "lxc"

        Returns a JSON object mapping node names to their guests.
        Permission required: VM.Audit on /
        """
        _validate_kind(kind)
        proxmox = create_proxmox_client()
        nodes = proxmox.nodes.get()
        result = {}
        for node_info in nodes:
            node_name = node_info["node"]
            target = (
                proxmox.nodes(node_name).qemu if kind == "qemu" else proxmox.nodes(node_name).lxc
            )
            result[node_name] = format_response(target.get())
        return json.dumps(result, indent=2)
