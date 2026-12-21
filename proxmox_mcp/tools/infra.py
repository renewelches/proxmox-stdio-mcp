"""Cluster infrastructure mutation tools (storage, network, firewall, HA, ACL, power).

All tools here are destructive and require confirmation (elicitation or a
one-time confirm_token). Writes go through anyio.to_thread.run_sync and the
confirm guard is called before any mutating call.
"""

import json
from typing import Any, Literal

import anyio
import requests
from mcp.server.mcpserver import Context, MCPServer
from proxmoxer.core import ResourceException

from proxmox_mcp.auth import create_proxmox_client
from proxmox_mcp.confirm import destructive, require_confirmation
from proxmox_mcp.errors import ProxmoxError, handle_proxmox_error
from proxmox_mcp.safety import redact
from proxmox_mcp.validation import (
    CONFIG_KEY_RE as _CONFIG_KEY_RE,
)
from proxmox_mcp.validation import (
    _firewall_base,
    coerce_bools,
    validate_config_keys,
    validate_firewall_target,
    validate_path_piece,
)

_BLOCKED_STOP_SERVICES = ("pveproxy", "pvedaemon", "pve-cluster", "corosync")
_MAX_PREVIEW_CHARS = 4000

_STORAGE = '["perm", "/storage", ["Datastore.Allocate"]]'
_STORAGE_ITEM = '["perm", "/storage/{storage}", ["Datastore.Allocate"]]'
_NODE_MOD = '["perm", "/nodes/{node}", ["Sys.Modify"]]'
_FW_WRITE = '["perm", "<scope path>", ["Sys.Modify"]] (VM.Config.Network for guests)'
_HA_WRITE = '["perm", "/", ["Sys.Console"]]'
_ACL_WRITE = '["perm", "/access", ["Permissions.Modify"]]'
_POWER_WRITE = '["perm", "/nodes/{node}", ["Sys.PowerMgmt"]]'


def _truncate(text: str, limit: int = _MAX_PREVIEW_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n... (truncated)"


def _join_delete(delete: list[str] | None, what: str = "options") -> str | None:
    if delete is None:
        return None
    if not isinstance(delete, list):
        raise ProxmoxError(f"Invalid {what} delete list {delete!r}: expected a list")
    if not delete:
        return None
    for key in delete:
        if not isinstance(key, str) or not _CONFIG_KEY_RE.fullmatch(key):
            raise ProxmoxError(
                f"Invalid {what} delete key {key!r}: allowed characters are letters, digits, "
                "underscore and hyphen"
            )
    return ",".join(str(key) for key in delete)


def _validate_type(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ProxmoxError(f"Invalid type {value!r}: expected a non-empty string")
    return value.strip()


def _pending_changes_diff(network: Any) -> Any:
    """Extract the pending-changes diff from a GET /nodes/{node}/network response."""
    if isinstance(network, dict) and "changes" in network:
        return network["changes"]
    if isinstance(network, dict):
        by_iface = {
            key: value
            for key, value in network.items()
            if isinstance(value, dict)
            and (value.get("pending") is not None or value.get("changes") is not None)
        }
        if by_iface:
            return by_iface
        return network
    if isinstance(network, list):
        pending_entries = [
            item
            for item in network
            if isinstance(item, dict)
            and (item.get("pending") is not None or item.get("changes") is not None)
        ]
        if pending_entries:
            return pending_entries
        return network
    return network


async def _power_preview(node: str, command: str):
    """Build the node power preview: the running guests on the node."""

    def _build():
        proxmox = create_proxmox_client()
        running = []
        for kind, resource in (
            ("qemu", proxmox.nodes(node).qemu),
            ("lxc", proxmox.nodes(node).lxc),
        ):
            try:
                guests = resource.get()
            except (ResourceException, requests.RequestException):
                guests = []
            for guest in guests or []:
                if isinstance(guest, dict) and guest.get("status") == "running":
                    running.append(
                        {"vmid": guest.get("vmid"), "name": guest.get("name"), "type": kind}
                    )
        action = "reboot" if command == "reboot" else "shut down"
        guest_list = ", ".join(f"{g['type']} {g['vmid']} ({g['name']})" for g in running) or "none"
        preview = {
            "node": node,
            "command": command,
            "running_guests": running,
            "warning": (
                f"WARNING: {action} of node {node} will interrupt {len(running)} running guest(s): "
                f"{guest_list}. This is a node-level action, not a guest action."
            ),
        }
        return proxmox, preview

    return await anyio.to_thread.run_sync(_build)


async def _network_apply_preview(node: str):
    """Build the network apply preview: the pending diff from the network GET."""

    def _build():
        proxmox = create_proxmox_client()
        try:
            network = proxmox.nodes(node).network.get()
        except (ResourceException, requests.RequestException):
            network = {}
        diff = _pending_changes_diff(network)
        diff_text = _truncate(json.dumps(diff, indent=2, default=str))
        preview = {
            "node": node,
            "pending_changes": diff_text,
            "warning": "a bad network config can cut the node off",
        }
        return proxmox, preview

    return await anyio.to_thread.run_sync(_build)


async def _firewall_delete_preview(scope: str, target: str, pos: int):
    """Build the firewall rule delete preview: the rule at that position."""

    def _build():
        proxmox = create_proxmox_client()
        try:
            rule = _firewall_base(proxmox, scope, target).rules(pos).get()
        except (ResourceException, requests.RequestException):
            rule = None
        return proxmox, rule

    return await anyio.to_thread.run_sync(_build)


def register(mcp: MCPServer) -> None:
    """Register cluster infrastructure tools with the MCP server."""

    @mcp.tool(title="Create storage", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_STORAGE)
    async def storage_create(
        storage: str,
        type: str,
        options: dict,
        ctx: Context,
        confirm_token: str | None = None,
    ) -> str:
        """Create a storage entry in the cluster.

        Args:
            storage: The storage name (e.g. "local-lvm")
            type: The storage type (e.g. "dir", "nfs", "lvmthin")
            options: Additional creation options passed to the Proxmox API
                (e.g. {"content": "images", "shared": 1})

        Returns a JSON object describing the change.
        Permission required: Datastore.Allocate on /storage
        """
        validate_path_piece(storage, "storage")
        type = _validate_type(type)
        validate_config_keys(options, "options")
        collision = {"storage", "type"} & set(options)
        if collision:
            raise ProxmoxError(f"options must not contain reserved key(s) {sorted(collision)!r}")
        params = coerce_bools(dict(options))
        preview = {
            "storage": storage,
            "type": type,
            "options": redact(params),
        }
        await require_confirmation(
            ctx,
            tool="storage_create",
            action=f"Create storage {storage!r}",
            preview=preview,
            args={"storage": storage, "type": type, "options": options},
            confirm_token=confirm_token,
        )
        proxmox = await anyio.to_thread.run_sync(create_proxmox_client)

        def _run():
            return proxmox.storage.post(storage=storage, type=type, **params)

        await anyio.to_thread.run_sync(_run)
        return json.dumps({"action": "storage_create", "storage": storage, "type": type})

    @mcp.tool(title="Update storage", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_STORAGE_ITEM)
    async def storage_update(
        storage: str,
        options: dict,
        ctx: Context,
        delete: list[str] | None = None,
        confirm_token: str | None = None,
    ) -> str:
        """Update an existing storage entry.

        Args:
            storage: The storage name (e.g. "local-lvm")
            options: Options to update (e.g. {"content": "images"})
            delete: Option keys to delete (e.g. ["path"])

        Returns a JSON object describing the change.
        Permission required: Datastore.Allocate on /storage/{storage}
        """
        validate_path_piece(storage, "storage")
        validate_config_keys(options, "options")
        params = coerce_bools(dict(options))
        delete_list = _join_delete(delete, "options")
        if delete_list:
            params["delete"] = delete_list
        preview = {
            "storage": storage,
            "options": redact(params),
            "delete": delete,
        }
        await require_confirmation(
            ctx,
            tool="storage_update",
            action=f"Update storage {storage!r}",
            preview=preview,
            args={"storage": storage, "options": options, "delete": delete},
            confirm_token=confirm_token,
        )
        proxmox = await anyio.to_thread.run_sync(create_proxmox_client)

        def _run():
            return proxmox.storage(storage).put(**params)

        await anyio.to_thread.run_sync(_run)
        return json.dumps({"action": "storage_update", "storage": storage})

    @mcp.tool(title="Delete storage", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_STORAGE)
    async def storage_delete(
        storage: str,
        ctx: Context,
        confirm_token: str | None = None,
    ) -> str:
        """Delete a storage entry from the cluster.

        The preview says the storage definition is removed; data on the target
        is not deleted.

        Args:
            storage: The storage name (e.g. "local-lvm")

        Returns a JSON object describing the change.
        Permission required: Datastore.Allocate on /storage
        """
        validate_path_piece(storage, "storage")
        preview = {
            "storage": storage,
            "warning": "removes the storage definition; data on the target is not deleted",
        }
        await require_confirmation(
            ctx,
            tool="storage_delete",
            action=f"Delete storage {storage!r}",
            preview=preview,
            args={"storage": storage},
            confirm_token=confirm_token,
        )
        proxmox = await anyio.to_thread.run_sync(create_proxmox_client)

        def _run():
            return proxmox.storage(storage).delete()

        await anyio.to_thread.run_sync(_run)
        return json.dumps({"action": "storage_delete", "storage": storage})

    @mcp.tool(title="Create node network interface", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_NODE_MOD)
    async def node_network_create(
        node: str,
        iface: str,
        type: str,
        options: dict,
        ctx: Context,
        confirm_token: str | None = None,
    ) -> str:
        """Create a network interface on a node (staged, not applied).

        Args:
            node: The node name (e.g. "pve1")
            iface: The interface name (e.g. "vmbr1")
            type: The interface type (e.g. "bridge", "bond", "vlan", "eth")
            options: Additional options (e.g. {"bridge": "vmbr0", "cidr": "10.0.0.0/24"})

        Returns a JSON object describing the change.
        Permission required: Sys.Modify on /nodes/{node}
        """
        validate_path_piece(node, "node")
        validate_path_piece(iface, "iface")
        type = _validate_type(type)
        validate_config_keys(options, "options")
        collision = {"iface", "type"} & set(options)
        if collision:
            raise ProxmoxError(f"options must not contain reserved key(s) {sorted(collision)!r}")
        params = coerce_bools(dict(options))
        params["iface"] = iface
        params["type"] = type
        preview = {
            "node": node,
            "iface": iface,
            "type": type,
            "options": redact(params),
        }
        await require_confirmation(
            ctx,
            tool="node_network_create",
            action=f"Create network interface {iface!r} on {node}",
            preview=preview,
            args={"node": node, "iface": iface, "type": type, "options": options},
            confirm_token=confirm_token,
        )
        proxmox = await anyio.to_thread.run_sync(create_proxmox_client)

        def _run():
            return proxmox.nodes(node).network.post(**params)

        await anyio.to_thread.run_sync(_run)
        return json.dumps({"action": "network_create", "node": node, "iface": iface})

    @mcp.tool(title="Update node network interface", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_NODE_MOD)
    async def node_network_update(
        node: str,
        iface: str,
        type: str,
        options: dict,
        ctx: Context,
        delete: list[str] | None = None,
        confirm_token: str | None = None,
    ) -> str:
        """Update a network interface on a node (staged, not applied).

        Args:
            node: The node name (e.g. "pve1")
            iface: The interface name (e.g. "vmbr1")
            type: The interface type (e.g. "bridge", "bond", "vlan", "eth")
            options: Options to update (e.g. {"cidr": "10.0.0.0/24"})
            delete: Option keys to delete (e.g. ["gateway"])

        Returns a JSON object describing the change.
        Permission required: Sys.Modify on /nodes/{node}
        """
        validate_path_piece(node, "node")
        validate_path_piece(iface, "iface")
        type = _validate_type(type)
        validate_config_keys(options, "options")
        params = coerce_bools(dict(options))
        params["type"] = type
        delete_list = _join_delete(delete, "options")
        if delete_list:
            params["delete"] = delete_list
        preview = {
            "node": node,
            "iface": iface,
            "type": type,
            "options": redact(params),
            "delete": delete,
        }
        await require_confirmation(
            ctx,
            tool="node_network_update",
            action=f"Update network interface {iface!r} on {node}",
            preview=preview,
            args={
                "node": node,
                "iface": iface,
                "type": type,
                "options": options,
                "delete": delete,
            },
            confirm_token=confirm_token,
        )
        proxmox = await anyio.to_thread.run_sync(create_proxmox_client)

        def _run():
            return proxmox.nodes(node).network(iface).put(**params)

        await anyio.to_thread.run_sync(_run)
        return json.dumps({"action": "network_update", "node": node, "iface": iface})

    @mcp.tool(title="Delete node network interface", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_NODE_MOD)
    async def node_network_delete(
        node: str,
        iface: str,
        ctx: Context,
        confirm_token: str | None = None,
    ) -> str:
        """Delete a network interface configuration from a node (staged).

        Args:
            node: The node name (e.g. "pve1")
            iface: The interface name (e.g. "vmbr1")

        Returns a JSON object describing the change.
        Permission required: Sys.Modify on /nodes/{node}
        """
        validate_path_piece(node, "node")
        validate_path_piece(iface, "iface")
        preview = {
            "node": node,
            "iface": iface,
            "effect": "delete network interface",
        }
        await require_confirmation(
            ctx,
            tool="node_network_delete",
            action=f"Delete network interface {iface!r} on {node}",
            preview=preview,
            args={"node": node, "iface": iface},
            confirm_token=confirm_token,
        )
        proxmox = await anyio.to_thread.run_sync(create_proxmox_client)

        def _run():
            return proxmox.nodes(node).network(iface).delete()

        await anyio.to_thread.run_sync(_run)
        return json.dumps({"action": "network_delete", "node": node, "iface": iface})

    @mcp.tool(title="Apply node network changes", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_NODE_MOD)
    async def node_network_apply(
        node: str,
        ctx: Context,
        confirm_token: str | None = None,
    ) -> str:
        """Apply the staged network configuration changes on a node.

        The preview shows the pending diff from the network GET (cut to 4000
        characters). A bad network config can cut the node off.

        Args:
            node: The node name (e.g. "pve1")

        Returns a JSON object describing the change.
        Permission required: Sys.Modify on /nodes/{node}
        """
        validate_path_piece(node, "node")
        proxmox, preview = await _network_apply_preview(node)
        await require_confirmation(
            ctx,
            tool="node_network_apply",
            action=f"Apply pending network changes on {node}",
            preview=preview,
            args={"node": node},
            confirm_token=confirm_token,
        )

        def _run():
            return proxmox.nodes(node).network.put()

        await anyio.to_thread.run_sync(_run)
        return json.dumps({"action": "network_apply", "node": node})

    @mcp.tool(title="Revert node network changes", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_NODE_MOD)
    async def node_network_revert(
        node: str,
        ctx: Context,
        confirm_token: str | None = None,
    ) -> str:
        """Revert the staged network configuration changes on a node.

        Args:
            node: The node name (e.g. "pve1")

        Returns a JSON object describing the change.
        Permission required: Sys.Modify on /nodes/{node}
        """
        validate_path_piece(node, "node")
        preview = {
            "node": node,
            "effect": "revert pending network changes",
        }
        await require_confirmation(
            ctx,
            tool="node_network_revert",
            action=f"Revert pending network changes on {node}",
            preview=preview,
            args={"node": node},
            confirm_token=confirm_token,
        )
        proxmox = await anyio.to_thread.run_sync(create_proxmox_client)

        def _run():
            return proxmox.nodes(node).network.delete()

        await anyio.to_thread.run_sync(_run)
        return json.dumps({"action": "network_revert", "node": node})

    @mcp.tool(title="Create firewall rule", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_FW_WRITE)
    async def firewall_rule_create(
        scope: str,
        target: str,
        rule: dict,
        ctx: Context,
        confirm_token: str | None = None,
    ) -> str:
        """Create a firewall rule.

        Args:
            scope: "cluster", "node", "qemu" or "lxc"
            target: "-" for cluster scope; the node name for node scope;
                "<node>:<vmid>" for qemu/lxc scope
            rule: Rule data (e.g. {"type": "in", "action": "accept", "source": "0.0.0.0/0"})

        Returns a JSON object describing the change.
        Permission required:
        - cluster scope: Sys.Modify on /
        - node scope: Sys.Modify on /nodes/{node}
        - guest scope: VM.Config.Network on /vms/{vmid}
        """
        validate_firewall_target(scope, target)
        validate_config_keys(rule, "rule")
        params = coerce_bools(dict(rule))
        preview = {"scope": scope, "target": target, "rule": redact(params)}
        await require_confirmation(
            ctx,
            tool="firewall_rule_create",
            action=f"Create firewall rule on {scope} {target}",
            preview=preview,
            args={"scope": scope, "target": target, "rule": rule},
            confirm_token=confirm_token,
        )
        proxmox = await anyio.to_thread.run_sync(create_proxmox_client)

        def _run():
            return _firewall_base(proxmox, scope, target).rules.post(**params)

        await anyio.to_thread.run_sync(_run)
        return json.dumps({"action": "firewall_rule_create", "scope": scope, "target": target})

    @mcp.tool(title="Update firewall rule", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_FW_WRITE)
    async def firewall_rule_update(
        scope: str,
        target: str,
        pos: int,
        rule: dict,
        ctx: Context,
        delete: list[str] | None = None,
        confirm_token: str | None = None,
    ) -> str:
        """Update the firewall rule at a position (or move it with "moveto").

        Args:
            scope: "cluster", "node", "qemu" or "lxc"
            target: "-" for cluster scope; the node name for node scope;
                "<node>:<vmid>" for qemu/lxc scope
            pos: The rule position to update
            rule: Rule data to update (e.g. {"action": "drop"})
            delete: Rule keys to delete (e.g. ["source"])

        Returns a JSON object describing the change.
        Permission required:
        - cluster scope: Sys.Modify on /
        - node scope: Sys.Modify on /nodes/{node}
        - guest scope: VM.Config.Network on /vms/{vmid}
        """
        validate_firewall_target(scope, target)
        validate_config_keys(rule, "rule")
        if not isinstance(pos, int) or isinstance(pos, bool) or pos < 0:
            raise ProxmoxError(f"Invalid pos {pos!r}: expected a non-negative integer")
        params = coerce_bools(dict(rule))
        delete_list = _join_delete(delete, "rule")
        if delete_list:
            params["delete"] = delete_list
        preview = {
            "scope": scope,
            "target": target,
            "pos": pos,
            "rule": redact(params),
            "delete": delete,
        }
        await require_confirmation(
            ctx,
            tool="firewall_rule_update",
            action=f"Update firewall rule #{pos} on {scope} {target}",
            preview=preview,
            args={"scope": scope, "target": target, "pos": pos, "rule": rule, "delete": delete},
            confirm_token=confirm_token,
        )
        proxmox = await anyio.to_thread.run_sync(create_proxmox_client)

        def _run():
            return _firewall_base(proxmox, scope, target).rules(pos).put(**params)

        await anyio.to_thread.run_sync(_run)
        return json.dumps(
            {"action": "firewall_rule_update", "scope": scope, "target": target, "pos": pos}
        )

    @mcp.tool(title="Delete firewall rule", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_FW_WRITE)
    async def firewall_rule_delete(
        scope: str,
        target: str,
        pos: int,
        ctx: Context,
        confirm_token: str | None = None,
    ) -> str:
        """Delete the firewall rule at a position.

        The preview fetches and shows the rule at that position.

        Args:
            scope: "cluster", "node", "qemu" or "lxc"
            target: "-" for cluster scope; the node name for node scope;
                "<node>:<vmid>" for qemu/lxc scope
            pos: The rule position to delete

        Returns a JSON object describing the change.
        Permission required:
        - cluster scope: Sys.Modify on /
        - node scope: Sys.Modify on /nodes/{node}
        - guest scope: VM.Config.Network on /vms/{vmid}
        """
        validate_firewall_target(scope, target)
        if not isinstance(pos, int) or isinstance(pos, bool) or pos < 0:
            raise ProxmoxError(f"Invalid pos {pos!r}: expected a non-negative integer")
        proxmox, rule = await _firewall_delete_preview(scope, target, pos)
        preview = {
            "scope": scope,
            "target": target,
            "pos": pos,
            "rule": redact(rule),
        }
        await require_confirmation(
            ctx,
            tool="firewall_rule_delete",
            action=f"Delete firewall rule #{pos} on {scope} {target}",
            preview=preview,
            args={"scope": scope, "target": target, "pos": pos},
            confirm_token=confirm_token,
        )

        def _run():
            return _firewall_base(proxmox, scope, target).rules(pos).delete()

        await anyio.to_thread.run_sync(_run)
        return json.dumps(
            {"action": "firewall_rule_delete", "scope": scope, "target": target, "pos": pos}
        )

    @mcp.tool(title="Add HA resource", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_HA_WRITE)
    async def ha_resource_add(
        sid: str,
        options: dict,
        ctx: Context,
        confirm_token: str | None = None,
    ) -> str:
        """Add a resource to the HA stack.

        Args:
            sid: The HA resource ID (e.g. "vm:100", "ct:100" or a bare "100")
            options: Additional options (e.g. {"group": "mygroup", "max_restart": 2})

        Returns a JSON object describing the change.
        Permission required: Sys.Console on /

        Note: in PVE 9, HA groups no longer exist; register the resource first
        and add it to an affinity rule instead.
        """
        validate_path_piece(sid, "sid")
        validate_config_keys(options, "options")
        collision = {"sid"} & set(options)
        if collision:
            raise ProxmoxError(f"options must not contain reserved key(s) {sorted(collision)!r}")
        params = coerce_bools(dict(options))
        preview = {"sid": sid, "options": redact(params)}
        await require_confirmation(
            ctx,
            tool="ha_resource_add",
            action=f"Add HA resource {sid!r}",
            preview=preview,
            args={"sid": sid, "options": options},
            confirm_token=confirm_token,
        )
        proxmox = await anyio.to_thread.run_sync(create_proxmox_client)

        def _run():
            return proxmox.cluster.ha.resources.post(sid=sid, **params)

        await anyio.to_thread.run_sync(_run)
        return json.dumps({"action": "ha_resource_add", "sid": sid})

    @mcp.tool(title="Remove HA resource", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_HA_WRITE)
    async def ha_resource_remove(
        sid: str,
        ctx: Context,
        confirm_token: str | None = None,
    ) -> str:
        """Remove a resource from the HA stack.

        Args:
            sid: The HA resource ID (e.g. "vm:100", "ct:100" or a bare "100")

        Returns a JSON object describing the change.
        Permission required: Sys.Console on /
        """
        validate_path_piece(sid, "sid")
        preview = {"sid": sid}
        await require_confirmation(
            ctx,
            tool="ha_resource_remove",
            action=f"Remove HA resource {sid!r}",
            preview=preview,
            args={"sid": sid},
            confirm_token=confirm_token,
        )
        proxmox = await anyio.to_thread.run_sync(create_proxmox_client)

        def _run():
            return proxmox.cluster.ha.resources(sid).delete()

        await anyio.to_thread.run_sync(_run)
        return json.dumps({"action": "ha_resource_remove", "sid": sid})

    @mcp.tool(title="Update ACL", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_ACL_WRITE)
    async def acl_update(
        path: str,
        roles: list[str],
        ctx: Context,
        users: list[str] | None = None,
        groups: list[str] | None = None,
        tokens: list[str] | None = None,
        propagate: bool = True,
        delete: bool = False,
        confirm_token: str | None = None,
    ) -> str:
        """Update the Access Control List at a path.

        At least one of users/groups/tokens is required.

        Args:
            path: The access control path (e.g. "/nodes/pve1")
            roles: Roles to add (or remove with delete=True)
            users: Users to add (or remove)
            groups: Groups to add (or remove)
            tokens: API tokens to add (or remove)
            propagate: Allow inheritance of permissions (default: True)
            delete: Remove permissions instead of adding them (default: False)

        Returns a JSON object describing the change.
        Permission required: Permissions.Modify on /access (approximate)
        """
        if not path or not str(path).strip():
            raise ProxmoxError("Invalid path: expected a non-empty string")
        if not isinstance(roles, list) or not roles:
            raise ProxmoxError("Invalid roles: expected a non-empty list")
        for entry in list(roles) + list(users or []) + list(groups or []) + list(tokens or []):
            if not isinstance(entry, str) or not entry.strip():
                raise ProxmoxError(f"Invalid list entry {entry!r}: expected a non-empty string")
        if not any([users, groups, tokens]):
            raise ProxmoxError("At least one of users, groups or tokens is required")

        def _join(value: list[str] | None) -> str | None:
            if not value:
                return None
            return ",".join(str(v) for v in value)

        params = {
            "path": path.strip(),
            "roles": _join(roles),
            "propagate": 1 if propagate else 0,
            "delete": 1 if delete else 0,
        }
        for key, value in (("users", users), ("groups", groups), ("tokens", tokens)):
            joined = _join(value)
            if joined:
                params[key] = joined
        preview = {
            "path": path.strip(),
            "roles": roles,
            "users": users,
            "groups": groups,
            "tokens": tokens,
            "propagate": propagate,
            "delete": delete,
        }
        await require_confirmation(
            ctx,
            tool="acl_update",
            action=f"Update ACL for path {path!r}",
            preview=preview,
            args={
                "path": path.strip(),
                "roles": roles,
                "users": users,
                "groups": groups,
                "tokens": tokens,
                "propagate": propagate,
                "delete": delete,
            },
            confirm_token=confirm_token,
        )
        proxmox = await anyio.to_thread.run_sync(create_proxmox_client)

        def _run():
            return proxmox.access.acl.put(**params)

        await anyio.to_thread.run_sync(_run)
        return json.dumps(
            {
                "action": "acl_update",
                "path": path.strip(),
                "roles": roles,
                "users": users,
                "groups": groups,
                "tokens": tokens,
                "propagate": propagate,
                "delete": delete,
            }
        )

    @mcp.tool(title="Node service action", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_NODE_MOD)
    async def node_service_action(
        node: str,
        service: str,
        action: Literal["start", "stop", "restart", "reload"],
        ctx: Context,
        confirm_token: str | None = None,
    ) -> str:
        """Start, stop, restart or reload a service on a node.

        Stopping pveproxy, pvedaemon, pve-cluster or corosync is refused: it
        would cut off API access; do it on the node itself.

        Args:
            node: The node name (e.g. "pve1")
            service: The service ID (e.g. "pveproxy")
            action: One of "start", "stop", "restart", "reload"

        Returns a JSON object describing the change.
        Permission required: Sys.Modify on /nodes/{node}
        """
        validate_path_piece(node, "node")
        validate_path_piece(service, "service")
        if action == "stop" and service in _BLOCKED_STOP_SERVICES:
            raise ProxmoxError(
                f"Refusing to stop {service!r}: it would cut off API access; "
                "do it on the node itself"
            )
        preview = {"node": node, "service": service, "action": action}
        await require_confirmation(
            ctx,
            tool="node_service_action",
            action=f"{action} service {service!r} on {node}",
            preview=preview,
            args={"node": node, "service": service, "action": action},
            confirm_token=confirm_token,
        )
        proxmox = await anyio.to_thread.run_sync(create_proxmox_client)

        def _run():
            resource = proxmox.nodes(node).services(service)
            return getattr(resource, action).post()

        await anyio.to_thread.run_sync(_run)
        return json.dumps(
            {"action": "node_service_action", "node": node, "service": service, "command": action}
        )

    @mcp.tool(title="Node power", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_POWER_WRITE)
    async def node_power(
        node: str,
        command: Literal["reboot", "shutdown"],
        ctx: Context,
        confirm_token: str | None = None,
    ) -> str:
        """Reboot or shut down a node.

        The preview lists the running guests on the node.

        Args:
            node: The node name (e.g. "pve1")
            command: "reboot" or "shutdown"

        Returns a JSON object describing the change.
        Permission required: Sys.PowerMgmt on /nodes/{node}
        """
        validate_path_piece(node, "node")
        proxmox, preview = await _power_preview(node, command)
        await require_confirmation(
            ctx,
            tool="node_power",
            action=f"{command} node {node}",
            preview=preview,
            args={"node": node, "command": command},
            confirm_token=confirm_token,
        )

        def _run():
            return proxmox.nodes(node).status.post(command=command)

        await anyio.to_thread.run_sync(_run)
        return json.dumps({"action": "node_power", "node": node, "command": command})
