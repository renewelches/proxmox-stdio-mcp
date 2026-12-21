"""Guest read resources (snapshots, pending, RRD, nextid, storage, backups)."""

import json

from mcp.server.mcpserver import MCPServer

from proxmox_mcp.auth import create_proxmox_client
from proxmox_mcp.confirm import READ
from proxmox_mcp.errors import ProxmoxError, handle_proxmox_error
from proxmox_mcp.formatting import format_response
from proxmox_mcp.guests import guest_api

_TIMEFRAMES = ("hour", "day", "week", "month", "year")

_VMS_AUDIT = '["perm", "/vms/{vmid}", ["VM.Audit"]]'


def _validate_kind(kind: str) -> str:
    if kind not in ("qemu", "lxc"):
        raise ProxmoxError(f"Invalid guest kind {kind!r}: expected 'qemu' or 'lxc'")
    return kind


def _parse_vmid(vmid) -> int:
    try:
        return int(vmid)
    except (TypeError, ValueError) as exc:
        raise ProxmoxError(f"Invalid vmid {vmid!r}: expected an integer") from exc


def _snapshots_impl(node: str, kind: str, vmid) -> str:
    kind = _validate_kind(kind)
    vmid = _parse_vmid(vmid)
    proxmox = create_proxmox_client()
    snapshots = guest_api(proxmox, node, kind, vmid).snapshot.get()
    return json.dumps(format_response(snapshots), indent=2)


def _pending_impl(node: str, kind: str, vmid) -> str:
    kind = _validate_kind(kind)
    vmid = _parse_vmid(vmid)
    proxmox = create_proxmox_client()
    pending = guest_api(proxmox, node, kind, vmid).pending.get()
    return json.dumps(format_response(pending), indent=2)


def _rrd_impl(node: str, kind: str, vmid, timeframe: str) -> str:
    kind = _validate_kind(kind)
    vmid = _parse_vmid(vmid)
    if timeframe not in _TIMEFRAMES:
        raise ProxmoxError(
            f"Invalid timeframe {timeframe!r}: expected one of {', '.join(_TIMEFRAMES)}"
        )
    proxmox = create_proxmox_client()
    data = guest_api(proxmox, node, kind, vmid).rrddata.get(timeframe=timeframe, cf="AVERAGE")
    return json.dumps(format_response(data), indent=2)


def _nextid_impl() -> str:
    proxmox = create_proxmox_client()
    next_vmid = proxmox.cluster.nextid.get()
    return json.dumps(format_response(next_vmid), indent=2)


def _storage_content_impl(node: str, storage: str) -> str:
    proxmox = create_proxmox_client()
    content = proxmox.nodes(node).storage(storage).content.get()
    return json.dumps(format_response(content), indent=2)


def _backup_jobs_impl() -> str:
    proxmox = create_proxmox_client()
    jobs = proxmox.cluster.backup.get()
    return json.dumps(format_response(jobs), indent=2)


def register(mcp: MCPServer) -> None:
    """Register guest read resources with the MCP server."""

    @mcp.tool(title="Get guest snapshots", annotations=READ)
    @handle_proxmox_error(_VMS_AUDIT)
    def get_guest_snapshots(node: str, kind: str, vmid: int) -> str:
        """List all snapshots of a QEMU VM or LXC container.

        Args:
            node: The node name (e.g. "pve1")
            kind: "qemu" or "lxc"
            vmid: The VM/container ID (e.g. 100)

        Returns a JSON list of snapshots.
        Permission required: VM.Audit on /vms/{vmid}
        """
        return _snapshots_impl(node, kind, vmid)

    @mcp.resource("proxmox://nodes/{node}/{kind}/{vmid}/snapshots", name="get_guest_snapshots")
    @handle_proxmox_error(_VMS_AUDIT)
    def get_guest_snapshots_resource(node: str, kind: str, vmid: str) -> str:
        """List all snapshots of a QEMU VM or LXC container."""
        return _snapshots_impl(node, kind, vmid)

    @mcp.tool(title="Get pending guest config", annotations=READ)
    @handle_proxmox_error(_VMS_AUDIT)
    def get_guest_pending(node: str, kind: str, vmid: int) -> str:
        """Get a guest's current and pending configuration values.

        Args:
            node: The node name (e.g. "pve1")
            kind: "qemu" or "lxc"
            vmid: The VM/container ID (e.g. 100)

        Returns a JSON object with the pending configuration.
        Permission required: VM.Audit on /vms/{vmid}
        """
        return _pending_impl(node, kind, vmid)

    @mcp.resource("proxmox://nodes/{node}/{kind}/{vmid}/pending", name="get_guest_pending")
    @handle_proxmox_error(_VMS_AUDIT)
    def get_guest_pending_resource(node: str, kind: str, vmid: str) -> str:
        """Get a guest's current and pending configuration values."""
        return _pending_impl(node, kind, vmid)

    @mcp.tool(title="Get guest RRD stats", annotations=READ)
    @handle_proxmox_error(_VMS_AUDIT)
    def get_guest_rrd(node: str, kind: str, vmid: int, timeframe: str) -> str:
        """Get RRD statistics for a guest (averages per the given timeframe).

        Args:
            node: The node name (e.g. "pve1")
            kind: "qemu" or "lxc"
            vmid: The VM/container ID (e.g. 100)
            timeframe: One of "hour", "day", "week", "month", "year"

        Returns a JSON list of RRD data points.
        Permission required: VM.Audit on /vms/{vmid}
        """
        return _rrd_impl(node, kind, vmid, timeframe)

    @mcp.resource("proxmox://nodes/{node}/{kind}/{vmid}/rrd/{timeframe}", name="get_guest_rrd")
    @handle_proxmox_error(_VMS_AUDIT)
    def get_guest_rrd_resource(node: str, kind: str, vmid: str, timeframe: str) -> str:
        """Get RRD statistics for a guest (averages per the given timeframe)."""
        return _rrd_impl(node, kind, vmid, timeframe)

    @mcp.tool(title="Get next free VMID", annotations=READ)
    @handle_proxmox_error("see description: any user can call this endpoint")
    def get_next_vmid() -> str:
        """Get the next free VMID (optionally asserting one is free).

        Any user can call this endpoint.

        Returns the next free VMID as JSON.
        """
        return _nextid_impl()

    @mcp.resource("proxmox://cluster/nextid", name="get_next_vmid")
    @handle_proxmox_error("see description: any user can call this endpoint")
    def get_next_vmid_resource() -> str:
        """Get the next free VMID (optionally asserting one is free)."""
        return _nextid_impl()

    @mcp.tool(title="Get storage content", annotations=READ)
    @handle_proxmox_error(
        '["perm", "/storage/{storage}", ["Datastore.Audit", "Datastore.AllocateSpace"], "any", 1]'
    )
    def get_storage_content(node: str, storage: str) -> str:
        """List the content stored in a storage pool.

        Args:
            node: The node name (e.g. "pve1")
            storage: The storage name (e.g. "local")

        Returns a JSON list of stored content.
        Permission required: Datastore.Audit or Datastore.AllocateSpace on /storage/{storage}
        """
        return _storage_content_impl(node, storage)

    @mcp.resource("proxmox://nodes/{node}/storage/{storage}/content", name="get_storage_content")
    @handle_proxmox_error(
        '["perm", "/storage/{storage}", ["Datastore.Audit", "Datastore.AllocateSpace"], "any", 1]'
    )
    def get_storage_content_resource(node: str, storage: str) -> str:
        """List the content stored in a storage pool."""
        return _storage_content_impl(node, storage)

    @mcp.tool(title="List backup jobs", annotations=READ)
    @handle_proxmox_error('["perm", "/", ["Sys.Audit"]]')
    def get_backup_jobs() -> str:
        """List the vzdump backup jobs configured on the cluster.

        Returns a JSON list of backup jobs.
        Permission required: Sys.Audit on /
        """
        return _backup_jobs_impl()

    @mcp.resource("proxmox://cluster/backup", name="get_backup_jobs")
    @handle_proxmox_error('["perm", "/", ["Sys.Audit"]]')
    def get_backup_jobs_resource() -> str:
        """List the vzdump backup jobs configured on the cluster."""
        return _backup_jobs_impl()
