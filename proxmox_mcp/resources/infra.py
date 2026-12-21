"""Cluster infrastructure read resources.

Reads for cluster resources/log, HA, firewall (cluster/node/guest scopes), SDN,
pools, access (users/groups/roles/ACL), Ceph status, and node services/syslog/
disks/certificates/subscription.
"""

import json

from mcp.server.mcpserver import MCPServer

from proxmox_mcp.auth import create_proxmox_client
from proxmox_mcp.confirm import READ
from proxmox_mcp.errors import handle_proxmox_error
from proxmox_mcp.formatting import format_response
from proxmox_mcp.safety import redact
from proxmox_mcp.validation import _firewall_base, validate_path_piece

_FW_AUDIT = '["perm", "<scope path>", ["Sys.Audit"]] (VM.Audit for guests)'


def _json(obj) -> str:
    return json.dumps(format_response(obj), indent=2)


def _json_redacted(obj) -> str:
    return json.dumps(redact(format_response(obj)), indent=2)


def _subscription_impl(node: str) -> str:
    validate_path_piece(node, "node")
    proxmox = create_proxmox_client()
    data = proxmox.nodes(node).subscription.get()
    data = redact(format_response(data))
    if isinstance(data, dict) and "key" in data:
        data["key"] = "<redacted>"
    return json.dumps(data, indent=2)


def register(mcp: MCPServer) -> None:
    """Register cluster infrastructure resources with the MCP server."""

    @mcp.tool(title="List cluster resources", annotations=READ)
    @mcp.resource("proxmox://cluster/resources")
    @handle_proxmox_error('["perm", "/", ["Sys.Audit"]]')
    def get_cluster_resources() -> str:
        """List all resources in the cluster (VMs, containers, nodes, storage, pools).

        Results are filtered by the user's rights.
        Permission required: Sys.Audit on /
        """
        proxmox = create_proxmox_client()
        return _json(proxmox.cluster.resources.get())

    @mcp.tool(title="Get cluster log", annotations=READ)
    @mcp.resource("proxmox://cluster/log")
    @handle_proxmox_error('["perm", "/", ["Sys.Syslog"]]')
    def get_cluster_log() -> str:
        """Read the cluster log (latest 200 entries).

        Permission required: Sys.Syslog on /
        """
        proxmox = create_proxmox_client()
        return _json(proxmox.cluster.log.get(max=200))

    @mcp.tool(title="Get HA status", annotations=READ)
    @mcp.resource("proxmox://cluster/ha/status")
    @handle_proxmox_error('["perm", "/", ["Sys.Audit"]]')
    def get_ha_status() -> str:
        """Get the current HA status of the cluster (quorate nodes, etc.).

        Permission required: Sys.Audit on /
        """
        proxmox = create_proxmox_client()
        return _json(proxmox.cluster.ha.status.current.get())

    @mcp.tool(title="List HA resources", annotations=READ)
    @mcp.resource("proxmox://cluster/ha/resources")
    @handle_proxmox_error('["perm", "/", ["Sys.Audit"]]')
    def get_ha_resources() -> str:
        """List all HA-managed resources (VMs, containers, etc.).

        Permission required: Sys.Audit on /
        """
        proxmox = create_proxmox_client()
        return _json(proxmox.cluster.ha.resources.get())

    @mcp.tool(title="List firewall rules", annotations=READ)
    @mcp.resource("proxmox://firewall/{scope}/{target}/rules")
    @handle_proxmox_error(_FW_AUDIT)
    def get_firewall_rules(scope: str, target: str) -> str:
        """List firewall rules for a scope.

        Args:
            scope: "cluster", "node", "qemu" or "lxc"
            target: "-" for cluster scope; the node name for node scope;
                "<node>:<vmid>" for qemu/lxc scope

        Permission required:
        - cluster scope: Sys.Audit on /
        - node scope: Sys.Audit on /nodes/{node}
        - guest scope: VM.Audit on /vms/{vmid}
        """
        proxmox = create_proxmox_client()
        return _json(_firewall_base(proxmox, scope, target).rules.get())

    @mcp.tool(title="Get firewall options", annotations=READ)
    @mcp.resource("proxmox://firewall/{scope}/{target}/options")
    @handle_proxmox_error(_FW_AUDIT)
    def get_firewall_options(scope: str, target: str) -> str:
        """Get the firewall options (policy, enable, ...) for a scope.

        Args:
            scope: "cluster", "node", "qemu" or "lxc"
            target: "-" for cluster scope; the node name for node scope;
                "<node>:<vmid>" for qemu/lxc scope

        Permission required:
        - cluster scope: Sys.Audit on /
        - node scope: Sys.Audit on /nodes/{node}
        - guest scope: VM.Audit on /vms/{vmid}
        """
        proxmox = create_proxmox_client()
        return _json(_firewall_base(proxmox, scope, target).options.get())

    @mcp.tool(title="List firewall aliases", annotations=READ)
    @mcp.resource("proxmox://cluster/firewall/aliases")
    @handle_proxmox_error('["perm", "/", ["Sys.Audit"]]')
    def get_firewall_aliases() -> str:
        """List cluster firewall aliases.

        Permission required: Sys.Audit on /
        """
        proxmox = create_proxmox_client()
        return _json(proxmox.cluster.firewall.aliases.get())

    @mcp.tool(title="List firewall IPSets", annotations=READ)
    @mcp.resource("proxmox://cluster/firewall/ipsets")
    @handle_proxmox_error('["perm", "/", ["Sys.Audit"]]')
    def get_firewall_ipsets() -> str:
        """List cluster firewall IPSets.

        Permission required: Sys.Audit on /
        """
        proxmox = create_proxmox_client()
        return _json(proxmox.cluster.firewall.ipset.get())

    @mcp.tool(title="List SDN zones", annotations=READ)
    @mcp.resource("proxmox://cluster/sdn/zones")
    @handle_proxmox_error('["perm", "/sdn/zones/{zone}", ["SDN.Audit"]]')
    def get_sdn_zones() -> str:
        """List SDN zones.

        Permission required: SDN.Audit on /sdn/zones/{zone}
        """
        proxmox = create_proxmox_client()
        return _json(proxmox.cluster.sdn.zones.get())

    @mcp.tool(title="List SDN VNets", annotations=READ)
    @mcp.resource("proxmox://cluster/sdn/vnets")
    @handle_proxmox_error('["perm", "/sdn/zones/{zone}/{vnet}", ["SDN.Audit"]]')
    def get_sdn_vnets() -> str:
        """List SDN VNets.

        Permission required: SDN.Audit on /sdn/zones/{zone}/{vnet}
        """
        proxmox = create_proxmox_client()
        return _json(proxmox.cluster.sdn.vnets.get())

    @mcp.tool(title="List pools", annotations=READ)
    @mcp.resource("proxmox://pools")
    @handle_proxmox_error('["perm", "/pool/{poolid}", ["Pool.Audit"]]')
    def get_pools() -> str:
        """List all pools in the cluster.

        Permission required: Pool.Audit on /pool/{poolid}
        """
        proxmox = create_proxmox_client()
        return _json(proxmox.pools.get())

    @mcp.tool(title="List users", annotations=READ)
    @mcp.resource("proxmox://access/users")
    @handle_proxmox_error(
        '["perm", "/access/users/{userid}", ["User.Modify", "Sys.Audit"], "any", 1]'
    )
    def get_users() -> str:
        """List all users (passwords and secrets are redacted).

        Permission required: User.Modify or Sys.Audit on /access/users/{userid}
        """
        proxmox = create_proxmox_client()
        return _json_redacted(proxmox.access.users.get())

    @mcp.tool(title="List groups", annotations=READ)
    @mcp.resource("proxmox://access/groups")
    @handle_proxmox_error(
        '["perm", "/access/groups/{groupid}", ["Sys.Audit", "Group.Allocate"], "any", 1]'
    )
    def get_groups() -> str:
        """List all groups (secrets are redacted).

        Permission required: Sys.Audit or Group.Allocate on /access/groups/{groupid}
        """
        proxmox = create_proxmox_client()
        return _json_redacted(proxmox.access.groups.get())

    @mcp.tool(title="List roles", annotations=READ)
    @mcp.resource("proxmox://access/roles")
    @handle_proxmox_error('["perm", "/access", ["Sys.Audit"]]')
    def get_roles() -> str:
        """List all roles (secrets are redacted).

        Permission required: Sys.Audit on /access
        """
        proxmox = create_proxmox_client()
        return _json_redacted(proxmox.access.roles.get())

    @mcp.tool(title="Get ACL", annotations=READ)
    @mcp.resource("proxmox://access/acl")
    @handle_proxmox_error('["perm", "/access", ["Sys.Audit", "Permissions.Modify"], "any", 1]')
    def get_acl() -> str:
        """Read the full access control list (secrets are redacted).

        Permission required: Sys.Audit or Permissions.Modify on /access
        """
        proxmox = create_proxmox_client()
        return _json_redacted(proxmox.access.acl.get())

    @mcp.tool(title="Get Ceph status", annotations=READ)
    @mcp.resource("proxmox://cluster/ceph/status")
    @handle_proxmox_error('["perm", "/", ["Sys.Audit", "Datastore.Audit"], "any", 1]')
    def get_ceph_status() -> str:
        """Get the Ceph status of the cluster.

        Permission required: Sys.Audit or Datastore.Audit on /
        """
        proxmox = create_proxmox_client()
        return _json(proxmox.cluster.ceph.status.get())

    @mcp.tool(title="List node services", annotations=READ)
    @mcp.resource("proxmox://nodes/{node}/services")
    @handle_proxmox_error('["perm", "/nodes/{node}", ["Sys.Audit"]]')
    def get_node_services(node: str) -> str:
        """List the services on a node (state, type, etc.).

        Args:
            node: The node name (e.g. "pve1")

        Permission required: Sys.Audit on /nodes/{node}
        """
        validate_path_piece(node, "node")
        proxmox = create_proxmox_client()
        return _json(proxmox.nodes(node).services.get())

    @mcp.tool(title="Get node syslog", annotations=READ)
    @mcp.resource("proxmox://nodes/{node}/syslog")
    @handle_proxmox_error('["perm", "/nodes/{node}", ["Sys.Syslog"]]')
    def get_node_syslog(node: str) -> str:
        """Read the syslog of a node (latest 200 entries).

        Args:
            node: The node name (e.g. "pve1")

        Permission required: Sys.Syslog on /nodes/{node}
        """
        validate_path_piece(node, "node")
        proxmox = create_proxmox_client()
        return _json(proxmox.nodes(node).syslog.get(limit=200))

    @mcp.tool(title="List node disks", annotations=READ)
    @mcp.resource("proxmox://nodes/{node}/disks")
    @handle_proxmox_error('["perm", "/nodes/{node}", ["Sys.Audit"]]')
    def get_node_disks(node: str) -> str:
        """List the disks on a node.

        Args:
            node: The node name (e.g. "pve1")

        Permission required: Sys.Audit on /nodes/{node}
        """
        validate_path_piece(node, "node")
        proxmox = create_proxmox_client()
        return _json(proxmox.nodes(node).disks.list.get())

    @mcp.tool(title="Get node certificates", annotations=READ)
    @mcp.resource("proxmox://nodes/{node}/certificates")
    @handle_proxmox_error('["perm", "/nodes/{node}", ["Sys.Audit"]]')
    def get_node_certificates(node: str) -> str:
        """Get the certificates of a node (secrets are redacted).

        Args:
            node: The node name (e.g. "pve1")

        Permission required: Sys.Audit on /nodes/{node}
        """
        validate_path_piece(node, "node")
        proxmox = create_proxmox_client()
        return _json_redacted(proxmox.nodes(node).certificates.info.get())

    @mcp.tool(title="Get node subscription", annotations=READ)
    @mcp.resource("proxmox://nodes/{node}/subscription")
    @handle_proxmox_error('["perm", "/nodes/{node}", ["Sys.Audit"]]')
    def get_node_subscription(node: str) -> str:
        """Get the subscription of a node (the key is redacted).

        Args:
            node: The node name (e.g. "pve1")

        Permission required: Sys.Audit on /nodes/{node}
        """
        return _subscription_impl(node)
