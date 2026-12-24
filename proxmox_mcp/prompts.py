"""Workflow prompts for common operations.

Each prompt is a short, numbered procedure written as instructions to the
assistant, naming the exact registered tools. Prompts that change anything
carry the shared safety rules verbatim; read-only prompts do not.

A prompt is registered only when every tool it names is registered on the
server (see PROMPT_TOOLS) — a prompt that names a missing tool would send the
assistant to a tool that does not exist.
"""

from mcp.server.mcpserver import MCPServer

_SAFETY = (
    "Safety rules: Destructive tools ask the user to confirm. If a tool returns "
    "CONFIRMATION REQUIRED, show the preview to the user and wait for their explicit "
    "yes before calling it again with confirm_token. Never confirm on the user's "
    "behalf. Stop and report if a step fails. Track long operations with "
    "get_task_status using the returned UPID."
)

# Every tool named by each prompt, as the rendered text names it. Kept honest by
# the smoke test, which checks that every tool name in a prompt's rendered text
# appears here.
PROMPT_TOOLS: dict[str, frozenset[str]] = {
    "cluster_health_check": frozenset(
        {
            "get_cluster_status",
            "get_nodes",
            "get_node_status",
            "get_ha_status",
            "get_ceph_status",
            "get_node_storage",
            "get_cluster_log",
            "get_node_subscription",
        }
    ),
    "safe_guest_update": frozenset(
        {
            "get_node_status",
            "get_guest_config",
            "guest_snapshot_create",
            "get_task_status",
            "vm_exec_update",
            "lxc_exec_update",
            "get_guest_status",
            "guest_snapshot_rollback",
            "guest_snapshot_delete",
        }
    ),
    "snapshot_before_change": frozenset(
        {
            "guest_snapshot_create",
            "get_task_status",
            "get_guest_snapshots",
            "guest_snapshot_rollback",
        }
    ),
    "migrate_guest": frozenset(
        {
            "get_node_status",
            "get_node_storage",
            "get_guest_config",
            "get_ha_resources",
            "guest_migrate",
            "get_task_status",
            "get_guest_status",
        }
    ),
    "backup_and_restore_test": frozenset(
        {
            "guest_backup",
            "get_task_status",
            "get_storage_content",
            "get_next_vmid",
            "guest_restore",
            "guest_power_on",
            "get_guest_status",
            "guest_delete",
        }
    ),
    "capacity_report": frozenset(
        {
            "get_cluster_resources",
            "get_node_status",
            "get_node_storage",
            "get_guest_rrd",
        }
    ),
    "troubleshoot_guest": frozenset(
        {
            "get_guest_status",
            "get_guest_config",
            "get_guest_pending",
            "get_guest_rrd",
            "list_node_tasks",
            "get_task_log",
            "get_node_syslog",
            "get_firewall_rules",
        }
    ),
}


def register(mcp: MCPServer, available_tools: set[str]) -> None:
    """Register the workflow prompts whose tools are all registered."""

    def _keep(name: str) -> bool:
        return PROMPT_TOOLS[name] <= available_tools

    if _keep("cluster_health_check"):

        @mcp.prompt(
            title="Cluster health check",
            description="Read-only health check of the whole cluster "
            "(quorum, nodes, HA, Ceph, storage, log, subscriptions).",
        )
        def cluster_health_check() -> str:
            return """Check the health of the whole cluster. No changes are to be made.

1. Call get_cluster_status to check the quorum and overall health.
2. Call get_nodes to list the nodes.
3. For each node, call get_node_status (CPU, memory, swap, load, uptime).
4. Call get_ha_status for the HA state.
5. Call get_ceph_status; if it reports that Ceph is not configured, skip this step and say so.
6. For each node, call get_node_storage and flag any storage pool over 80% used.
7. Call get_cluster_log and note recent errors.
8. For each node, call get_node_subscription and note the status.

Output a short report: one status line per area (cluster, nodes, HA, Ceph, storage,
log, subscription), then a prioritised list of issues, blockers first.
Do not change anything."""

    if _keep("safe_guest_update"):

        @mcp.prompt(
            title="Safe guest update",
            description="Snapshot a guest, update its packages, verify it, and offer rollback.",
        )
        def safe_guest_update(node: str, vmid: str, kind: str = "qemu") -> str:
            return f"""Update guest {kind} {vmid} on {node} safely.

1. Read status and config: call get_node_status for {node}, then get_guest_config
   with kind "{kind}" for the guest.
2. Create a snapshot with guest_snapshot_create, snapname "pre-update-<date>"
   (e.g. pre-update-2026-12-21). Track the task with get_task_status using the
   returned UPID.
3. Run the update: vm_exec_update (QEMU) or lxc_exec_update (LXC) with command
   "apt-get update", then "apt-get upgrade -y". Track the task with get_task_status
   using the returned UPID.
4. Verify the guest: call get_guest_status with kind "{kind}" for
   {node}:{vmid} and confirm it is running. Check that its services respond; if
   you cannot confirm a service responded, say so rather than claiming success.
5. If the guest is broken, OFFER guest_snapshot_rollback (it asks for confirmation).
   Do not roll back without the user's explicit yes.
6. If it is fine, ask whether to delete the snapshot (guest_snapshot_delete, which
   asks for confirmation).

{_SAFETY}"""

    if _keep("snapshot_before_change"):

        @mcp.prompt(
            title="Snapshot before change",
            description="Create a named snapshot, confirm it exists, then do the change.",
        )
        def snapshot_before_change(
            node: str, vmid: str, kind: str = "qemu", change: str = ""
        ) -> str:
            requested = change or "the requested change"
            return f"""Prepare {kind} {vmid} on {node} before the change: {requested}.

1. Call guest_snapshot_create with snapname named after the change (e.g. "pre-<change>",
   lowercased, spaces replaced by hyphens, e.g. pre-disk-resize). Track the task with
   get_task_status using the returned UPID.
2. Confirm the snapshot exists: call get_guest_snapshots for {node}:{vmid} and check
   the new snapname appears.
3. Only after step 2 succeeds, do the change itself.
4. Remind the user how to roll back: guest_snapshot_rollback restores the snapshot
   (it asks for confirmation; all changes since the snapshot are lost).

{_SAFETY}"""

    if _keep("migrate_guest"):

        @mcp.prompt(
            title="Migrate guest",
            description="Pre-check a migration target, migrate the guest, track and verify.",
        )
        def migrate_guest(node: str, vmid: str, target: str, kind: str = "qemu") -> str:
            return f"""Migrate {kind} {vmid} from {node} to {target}.

1. Check the target: call get_node_status for {target} (it must be online, with CPU
   and RAM headroom) and get_node_storage for {target} (enough storage headroom for
   the guest's disks).
2. Check the guest: call get_guest_config with kind "{kind}" for
   {node}:{vmid} and look for local-only disks and passthrough devices (e.g. local
   disks not on shared storage, USB/PCI passthrough). If any are found, warn the
   user and do not migrate without their explicit go-ahead.
3. Check the HA state: call get_ha_resources. If the guest is HA-managed, note that
   the migration changes HA ownership.
4. Migrate with guest_migrate. For LXC this is a restart migration: the container
   briefly stops; say so to the user. For QEMU, online migration is live.
5. Track the task with get_task_status using the returned UPID.
6. Verify on the target: call get_guest_status with kind "{kind}" for
   {target}:{vmid} and confirm the guest is running there.

{_SAFETY}"""

    if _keep("backup_and_restore_test"):

        @mcp.prompt(
            title="Backup and restore test",
            description="Back up a guest in snapshot mode and restore it to a "
            "fresh VMID as a test.",
        )
        def backup_and_restore_test(
            node: str, vmid: str, kind: str = "qemu", storage: str = ""
        ) -> str:
            target_storage = storage or "local"
            return f"""Back up {kind} {vmid} on {node} and test the restore.

1. Call guest_backup with mode "snapshot" (the guest keeps running). Pass storage
   "{target_storage}" if one is given, otherwise use the default. Track the task with
   get_task_status using the returned UPID.
2. After the backup completes, call get_storage_content for {node} and storage
   "{target_storage}" and find the archive that was just written.
3. Call get_next_vmid for the NEW vmid for the test copy.
4. Call guest_restore to the NEW vmid with unique=true and NEVER force over the
   original guest.
5. Start the restored copy: guest_power_on with kind "{kind}" and action "start",
   then verify it with get_guest_status with kind "{kind}" on the target node.
6. Then OFFER guest_delete of the test copy (it asks for confirmation; delete only
   the test copy, never the original).

{_SAFETY}"""

    if _keep("capacity_report"):

        @mcp.prompt(
            title="Capacity report",
            description="Read-only per-node capacity and overcommit report.",
        )
        def capacity_report() -> str:
            return """Build a capacity report for the cluster. No changes are to be made.

1. Call get_cluster_resources for the overall overview.
2. For each node, call get_node_status (CPU, memory, swap, load, uptime).
3. For each node, call get_node_storage (usage per pool).
4. For the top consumers (the guests using the most CPU/memory, e.g. the top 5
   from get_cluster_resources), call get_guest_rrd with timeframe "day".

Output a per-node table (node, CPU, memory, storage used/total, overcommit
ratios), then recommendations (what to move, resize or add, and why).
Do not change anything."""

    if _keep("troubleshoot_guest"):

        @mcp.prompt(
            title="Troubleshoot guest",
            description="Read-only diagnosis of a guest: status, config, RRD, tasks, "
            "syslog, firewall.",
        )
        def troubleshoot_guest(node: str, vmid: str, kind: str = "qemu") -> str:
            return f"""Diagnose {kind} {vmid} on {node}. Read-only first;
do not change anything without asking.

1. Status and config: call get_guest_status with kind "{kind}" for
   {node}:{vmid}, then get_guest_config with kind "{kind}", and
   get_guest_pending for {node}:{vmid}.
2. Call get_guest_rrd for {node}:{vmid} with timeframe "hour".
3. Call list_node_tasks for {node} and filter to tasks for this vmid; for any failed
   task, call get_task_log for it.
4. Call get_node_syslog for {node} and note anything related to this guest.
5. Call get_firewall_rules for scope "qemu" (QEMU) or "lxc" (LXC), target
   "{node}:{vmid}", and check whether the guest is allowed outbound traffic.

Output a diagnosis (what is wrong or suspicious, with evidence) plus proposed fixes.
Do not change anything without asking."""
