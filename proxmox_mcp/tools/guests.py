"""Guest management tools for QEMU VMs and LXC containers."""

import json
import re
from typing import Any, Literal

import anyio
import requests
from mcp.server.mcpserver import Context, MCPServer
from proxmoxer.core import ResourceException

from proxmox_mcp.auth import create_proxmox_client
from proxmox_mcp.confirm import destructive, ensure_writable, mutating, require_confirmation
from proxmox_mcp.errors import ProxmoxError, handle_proxmox_error
from proxmox_mcp.guests import guest_api, guest_preview, task_json

_DESTRUCTIVE_KEY_RE = re.compile(
    r"^(scsi|virtio|sata|ide|efidisk|tpmstate|unused|net|mp|rootfs|hostpci|usb)\d*$",
    re.IGNORECASE,
)

_VMS_ALLOCATE = '["perm", "/vms/{vmid}", ["VM.Allocate"]]'
_VMS_CLONE = (
    '["and", ["perm", "/vms/{vmid}", ["VM.Clone"]], ["perm", "/vms/{newid}", ["VM.Allocate"]]]'
)
_VMS_CONFIG_OPTIONS = (
    '["perm", "/vms/{vmid}", ["VM.Config.Disk", "VM.Config.CPU", "VM.Config.Memory", '
    '"VM.Config.Network", "VM.Config.Options"], "any", 1]'
)
_VMS_CONFIG_DISK = '["perm", "/vms/{vmid}", ["VM.Config.Disk"]]'
_VMS_SNAPSHOT = '["perm", "/vms/{vmid}", ["VM.Snapshot"]]'
_VMS_SNAPSHOT_ROLLBACK = '["perm", "/vms/{vmid}", ["VM.Snapshot.Rollback"]]'
_VMS_BACKUP = (
    '["and", ["perm", "/vms/{vmid}", ["VM.Backup"]], '
    '["perm", "/storage/{storage}", ["Datastore.AllocateSpace"]]]'
)
_VMS_MIGRATE = '["perm", "/vms/{vmid}", ["VM.Migrate"]]'


def _validate_kind(kind: str) -> str:
    if kind not in ("qemu", "lxc"):
        raise ProxmoxError(f"Invalid guest kind {kind!r}: expected 'qemu' or 'lxc'")
    return kind


def _as_int(value: bool) -> int:
    return 1 if value else 0


def _coerce_bools(params: dict) -> dict:
    """Convert boolean parameter values to 0/1, as Proxmox expects."""
    return {k: (_as_int(v) if isinstance(v, bool) else v) for k, v in params.items()}


def _is_destructive_config(changes: dict, delete: list[str] | None) -> bool:
    """Whether a config change is destructive enough to require confirmation."""
    if delete:
        return True
    for key in changes:
        normalized = str(key).strip().lower()
        if normalized in ("delete", "revert"):
            return True
        if _DESTRUCTIVE_KEY_RE.match(normalized):
            return True
    return False


def register(mcp: MCPServer) -> None:
    """Register guest management tools with the MCP server."""

    @mcp.tool(title="Create guest", annotations=mutating(idempotent=False))
    @handle_proxmox_error(_VMS_ALLOCATE)
    def guest_create(
        kind: Literal["qemu", "lxc"], node: str, vmid: int | None, options: dict
    ) -> str:
        """Create a QEMU VM or LXC container.

        Args:
            kind: "qemu" or "lxc"
            node: The node name (e.g. "pve1")
            vmid: The new guest ID; if omitted, the next free ID from /cluster/nextid is used
            options: Creation options passed through to the Proxmox API (e.g.
                {"name": "web", "ostemplate": "local:vztmpl/...", "cores": 2, "memory": 1024})

        Returns the task UPID for tracking the operation.
        Permission required: VM.Allocate on /vms/{vmid}

        Options {"archive", "restore", "force"} are rejected — use guest_restore instead.
        """
        _validate_kind(kind)
        rejected = [
            key for key in options if str(key).strip().lower() in ("archive", "restore", "force")
        ]
        if rejected:
            raise ProxmoxError(
                f"Unsupported creation option(s) {rejected!r}: restoring or overwriting a guest "
                "is not a create. Use guest_restore instead."
            )
        ensure_writable()
        proxmox = create_proxmox_client()
        if vmid is None:
            vmid = proxmox.cluster.nextid.get()
        params = _coerce_bools(dict(options))
        params["vmid"] = vmid
        target = proxmox.nodes(node).qemu if kind == "qemu" else proxmox.nodes(node).lxc
        upid = target.post(**params)
        return task_json(upid, "create", kind, vmid, node)

    @mcp.tool(title="Clone guest", annotations=mutating(idempotent=False))
    @handle_proxmox_error(_VMS_CLONE)
    def guest_clone(
        kind: Literal["qemu", "lxc"],
        node: str,
        vmid: int,
        newid: int | None,
        name: str | None,
        full: bool = True,
        target: str | None = None,
        storage: str | None = None,
    ) -> str:
        """Clone (copy or linked clone) a QEMU VM or LXC container.

        Args:
            kind: "qemu" or "lxc"
            node: The node name (e.g. "pve1")
            vmid: The ID of the guest to clone
            newid: The new guest ID; if omitted, the next free ID from /cluster/nextid is used
            name: The new name ("name" for QEMU, "hostname" for LXC);
                if omitted, the source name is reused
            full: Create a full copy of all disks (default: True)
            target: Target node (only allowed if the original guest is on shared storage)
            storage: Target storage for a full clone

        Returns the task UPID for tracking the operation.
        Permission required: VM.Clone on /vms/{vmid} and VM.Allocate on /vms/{newid}
        """
        _validate_kind(kind)
        ensure_writable()
        proxmox = create_proxmox_client()
        if newid is None:
            newid = proxmox.cluster.nextid.get()
        params: dict[str, Any] = {"newid": newid, "full": _as_int(full)}
        if target is not None:
            params["target"] = target
        if storage is not None:
            params["storage"] = storage
        if name is not None:
            params["hostname" if kind == "lxc" else "name"] = name
        upid = guest_api(proxmox, node, kind, vmid).clone.post(**params)
        return task_json(upid, "clone", kind, newid, node, source_vmid=vmid)

    @mcp.tool(title="Set guest config", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_VMS_CONFIG_OPTIONS)
    async def guest_config_set(
        kind: Literal["qemu", "lxc"],
        node: str,
        vmid: int,
        changes: dict,
        ctx: Context,
        delete: list[str] | None = None,
        confirm_token: str | None = None,
    ) -> str:
        """Set configuration options on a QEMU VM or LXC container.

        Changes to disk/network-related keys and any explicit delete list are
        destructive and require user confirmation (elicitation or confirm_token).

        Args:
            kind: "qemu" or "lxc"
            node: The node name (e.g. "pve1")
            vmid: The VM/container ID (e.g. 100)
            changes: Configuration options to set, e.g. {"memory": 4096, "cores": 2}
            delete: Configuration keys to delete (e.g. ["scsi1"])

        Returns a JSON object describing the change.
        Permission required: VM.Config.* (any of Disk, CPU, Memory, Network, Options) on /vms/{vmid}
        """
        _validate_kind(kind)
        destructive_change = _is_destructive_config(changes, delete)
        if destructive_change:
            proxmox, preview = await guest_preview(node, vmid, kind, "config change")
            await require_confirmation(
                ctx,
                tool="guest_config_set",
                action=f"Change config of {kind} {vmid} on {node}",
                preview=preview,
                args={
                    "kind": kind,
                    "node": node,
                    "vmid": vmid,
                    "changes": changes,
                    "delete": delete,
                },
                confirm_token=confirm_token,
            )
        else:
            ensure_writable()
            proxmox = await anyio.to_thread.run_sync(create_proxmox_client)
        params = _coerce_bools(dict(changes))
        if delete:
            params["delete"] = ",".join(delete)
        await anyio.to_thread.run_sync(
            lambda: guest_api(proxmox, node, kind, vmid).config.put(**params)
        )
        return json.dumps({"action": "config_set", "type": kind, "vmid": vmid, "node": node})

    @mcp.tool(title="Resize guest disk", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_VMS_CONFIG_DISK)
    async def guest_disk_resize(
        kind: Literal["qemu", "lxc"],
        node: str,
        vmid: int,
        disk: str,
        size: str,
        ctx: Context,
        confirm_token: str | None = None,
    ) -> str:
        """Resize a QEMU VM disk or LXC container volume.

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            kind: "qemu" or "lxc"
            node: The node name (e.g. "pve1")
            vmid: The VM/container ID (e.g. 100)
            disk: The disk/volume to resize (e.g. "scsi0" for QEMU, "rootfs" for LXC)
            size: The new size (e.g. "+10G" to add 10 GB, or "20G" for an absolute size)

        Returns a JSON object describing the change.
        Permission required: VM.Config.Disk on /vms/{vmid}
        """
        _validate_kind(kind)
        proxmox, preview = await guest_preview(node, vmid, kind, f"resize {disk}")
        await require_confirmation(
            ctx,
            tool="guest_disk_resize",
            action=f"Resize disk {disk} on {kind} {vmid} on {node}",
            preview=preview,
            args={
                "kind": kind,
                "node": node,
                "vmid": vmid,
                "disk": disk,
                "size": size,
            },
            confirm_token=confirm_token,
        )
        await anyio.to_thread.run_sync(
            lambda: guest_api(proxmox, node, kind, vmid).resize.put(disk=disk, size=size)
        )
        return json.dumps(
            {
                "action": "disk_resize",
                "type": kind,
                "vmid": vmid,
                "node": node,
                "disk": disk,
                "size": size,
            }
        )

    @mcp.tool(title="Move guest disk", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_VMS_CONFIG_DISK)
    async def guest_disk_move(
        kind: Literal["qemu", "lxc"],
        node: str,
        vmid: int,
        disk: str,
        storage: str,
        ctx: Context,
        delete_source: bool = False,
        confirm_token: str | None = None,
    ) -> str:
        """Move a guest disk/volume to a different storage.

        For QEMU, moves a disk (move_disk); for LXC, moves a volume
        (move_volume).

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            kind: "qemu" or "lxc"
            node: The node name (e.g. "pve1")
            vmid: The VM/container ID (e.g. 100)
            disk: The disk/volume to move (e.g. "scsi0" for QEMU, "rootfs" for LXC)
            storage: The target storage (e.g. "local-lvm")
            delete_source: Delete the original disk/volume after the move (default: False)

        Returns the task UPID for tracking the operation.
        Permission required: VM.Config.Disk on /vms/{vmid}
        """
        _validate_kind(kind)
        proxmox, preview = await guest_preview(node, vmid, kind, f"move {disk}")
        await require_confirmation(
            ctx,
            tool="guest_disk_move",
            action=f"Move disk {disk} on {kind} {vmid} to {storage}",
            preview=preview,
            args={
                "kind": kind,
                "node": node,
                "vmid": vmid,
                "disk": disk,
                "storage": storage,
                "delete_source": delete_source,
            },
            confirm_token=confirm_token,
        )

        def _run():
            target = guest_api(proxmox, node, kind, vmid)
            if kind == "qemu":
                return target.move_disk.post(
                    disk=disk, storage=storage, delete=_as_int(delete_source)
                )
            return target.move_volume.post(
                volume=disk, storage=storage, delete=_as_int(delete_source)
            )

        upid = await anyio.to_thread.run_sync(_run)
        return task_json(upid, "disk_move", kind, vmid, node, disk=disk, storage=storage)

    @mcp.tool(title="Create guest snapshot", annotations=mutating(idempotent=False))
    @handle_proxmox_error(_VMS_SNAPSHOT)
    def guest_snapshot_create(
        kind: Literal["qemu", "lxc"],
        node: str,
        vmid: int,
        snapname: str,
        description: str = "",
        vmstate: bool = False,
    ) -> str:
        """Create a snapshot of a QEMU VM or LXC container.

        Args:
            kind: "qemu" or "lxc"
            node: The node name (e.g. "pve1")
            vmid: The VM/container ID (e.g. 100)
            snapname: The snapshot name (e.g. "before-update")
            description: A textual description or comment (optional)
            vmstate: Also save the VM state (QEMU only; the VM must be running to have a state)

        Returns the task UPID for tracking the operation.
        Permission required: VM.Snapshot on /vms/{vmid}
        """
        _validate_kind(kind)
        if kind == "lxc" and vmstate:
            raise ProxmoxError("vmstate is only supported for QEMU VMs")
        ensure_writable()
        proxmox = create_proxmox_client()
        params: dict[str, Any] = {"snapname": snapname}
        if description:
            params["description"] = description
        if kind == "qemu" and vmstate:
            params["vmstate"] = 1
        upid = guest_api(proxmox, node, kind, vmid).snapshot.post(**params)
        return task_json(upid, "snapshot", kind, vmid, node, snapname=snapname)

    @mcp.tool(title="Rollback guest snapshot", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_VMS_SNAPSHOT_ROLLBACK)
    async def guest_snapshot_rollback(
        kind: Literal["qemu", "lxc"],
        node: str,
        vmid: int,
        snapname: str,
        ctx: Context,
        start: bool = False,
        confirm_token: str | None = None,
    ) -> str:
        """Roll a QEMU VM or LXC container back to a snapshot.

        All changes since the snapshot are lost.

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            kind: "qemu" or "lxc"
            node: The node name (e.g. "pve1")
            vmid: The VM/container ID (e.g. 100)
            snapname: The snapshot to roll back to (e.g. "before-update")
            start: Start the guest after the rollback (default: False)

        Returns the task UPID for tracking the operation.
        Permission required: VM.Snapshot.Rollback on /vms/{vmid}
        """
        _validate_kind(kind)
        proxmox, preview = await guest_preview(node, vmid, kind, f"rollback to {snapname}")
        preview["warning"] = f"All changes since snapshot {snapname!r} are lost"
        await require_confirmation(
            ctx,
            tool="guest_snapshot_rollback",
            action=f"Roll back {kind} {vmid} on {node} to snapshot {snapname!r}",
            preview=preview,
            args={
                "kind": kind,
                "node": node,
                "vmid": vmid,
                "snapname": snapname,
                "start": start,
            },
            confirm_token=confirm_token,
        )
        upid = await anyio.to_thread.run_sync(
            lambda: (
                guest_api(proxmox, node, kind, vmid)
                .snapshot(snapname)
                .rollback.post(start=_as_int(start))
            )
        )
        return task_json(upid, "rollback", kind, vmid, node, snapname=snapname)

    @mcp.tool(title="Delete guest snapshot", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_VMS_SNAPSHOT)
    async def guest_snapshot_delete(
        kind: Literal["qemu", "lxc"],
        node: str,
        vmid: int,
        snapname: str,
        ctx: Context,
        confirm_token: str | None = None,
    ) -> str:
        """Delete a snapshot of a QEMU VM or LXC container.

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            kind: "qemu" or "lxc"
            node: The node name (e.g. "pve1")
            vmid: The VM/container ID (e.g. 100)
            snapname: The snapshot to delete (e.g. "before-update")

        Returns the task UPID for tracking the operation.
        Permission required: VM.Snapshot on /vms/{vmid}
        """
        _validate_kind(kind)
        proxmox, preview = await guest_preview(node, vmid, kind, f"delete snapshot {snapname}")
        await require_confirmation(
            ctx,
            tool="guest_snapshot_delete",
            action=f"Delete snapshot {snapname!r} of {kind} {vmid} on {node}",
            preview=preview,
            args={"kind": kind, "node": node, "vmid": vmid, "snapname": snapname},
            confirm_token=confirm_token,
        )
        upid = await anyio.to_thread.run_sync(
            lambda: guest_api(proxmox, node, kind, vmid).snapshot(snapname).delete()
        )
        return task_json(upid, "snapshot_delete", kind, vmid, node, snapname=snapname)

    @mcp.tool(title="Back up guest", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_VMS_BACKUP)
    async def guest_backup(
        node: str,
        vmid: int,
        ctx: Context,
        storage: str | None = None,
        mode: Literal["snapshot", "suspend", "stop"] = "snapshot",
        compress: str = "zstd",
        notes: str | None = None,
        confirm_token: str | None = None,
    ) -> str:
        """Back up a QEMU VM or LXC container with vzdump.

        In "suspend" or "stop" mode the guest is interrupted, so user
        confirmation (elicitation or confirm_token) is required. In "snapshot"
        mode the guest keeps running.

        Destructive: requires user confirmation for "suspend" and "stop" modes.

        Args:
            node: The node name (e.g. "pve1")
            vmid: The VM/container ID (e.g. 100)
            storage: The backup storage (e.g. "local"); if omitted, the job's default is used
            mode: Backup mode: "snapshot" (default), "suspend" or "stop"
            compress: Compression method (default: "zstd")
            notes: Notes for the backup (sent as the vzdump notes-template)

        Returns the task UPID for tracking the operation.
        Permission required: VM.Backup on /vms/{vmid} and Datastore.AllocateSpace on
        /storage/{storage}
        """
        params = {"vmid": str(vmid), "mode": mode, "compress": compress}
        if storage is not None:
            params["storage"] = storage
        if notes is not None:
            params["notes-template"] = notes
        ensure_writable()
        proxmox = await anyio.to_thread.run_sync(create_proxmox_client)
        if mode in ("suspend", "stop"):
            preview = {
                "node": node,
                "vmid": vmid,
                "effect": f"backup ({mode} mode)",
                "warning": f"The guest will be interrupted in {mode} mode",
            }
            await require_confirmation(
                ctx,
                tool="guest_backup",
                action=f"Back up guest {vmid} on {node} ({mode} mode)",
                preview=preview,
                args={
                    "node": node,
                    "vmid": vmid,
                    "storage": storage,
                    "mode": mode,
                    "compress": compress,
                    "notes": notes,
                },
                confirm_token=confirm_token,
            )
        upid = await anyio.to_thread.run_sync(lambda: proxmox.nodes(node).vzdump.post(**params))
        return json.dumps(
            {
                "upid": upid,
                "action": "backup",
                "node": node,
                "vmid": vmid,
                "storage": storage,
                "mode": mode,
            }
        )

    @mcp.tool(title="Restore guest from backup", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_VMS_BACKUP)
    async def guest_restore(
        kind: Literal["qemu", "lxc"],
        node: str,
        vmid: int,
        archive: str,
        ctx: Context,
        storage: str | None = None,
        force: bool = False,
        unique: bool = False,
        confirm_token: str | None = None,
    ) -> str:
        """Restore a QEMU VM or LXC container from a vzdump backup archive.

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            kind: "qemu" or "lxc"
            node: The node name (e.g. "pve1")
            vmid: The VM/container ID to restore into (e.g. 100)
            archive: The backup archive (a storage volume identifier or a file path)
            storage: Default storage for the restored guest
            force: Allow overwriting an existing guest with the same ID
            unique: Assign a unique random MAC address and do not adopt the backup's guest ID

        Returns the task UPID for tracking the operation.
        Permission required: VM.Backup on /vms/{vmid}
        """
        _validate_kind(kind)
        proxmox, preview = await guest_preview(node, vmid, kind, "restore")
        if force:
            preview["warning"] = f"OVERWRITES existing guest {vmid}"
        await require_confirmation(
            ctx,
            tool="guest_restore",
            action=f"Restore {kind} {vmid} on {node} from {archive}",
            preview=preview,
            args={
                "kind": kind,
                "node": node,
                "vmid": vmid,
                "archive": archive,
                "storage": storage,
                "force": force,
                "unique": unique,
            },
            confirm_token=confirm_token,
        )
        params: dict[str, Any] = {
            "vmid": vmid,
            "force": _as_int(force),
            "unique": _as_int(unique),
        }
        if storage is not None:
            params["storage"] = storage
        if kind == "qemu":
            params["archive"] = archive
        else:
            params["ostemplate"] = archive
            params["restore"] = 1
        target = proxmox.nodes(node).qemu if kind == "qemu" else proxmox.nodes(node).lxc
        upid = await anyio.to_thread.run_sync(lambda: target.post(**params))
        return task_json(upid, "restore", kind, vmid, node, archive=archive)

    @mcp.tool(title="Migrate guest", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_VMS_MIGRATE)
    async def guest_migrate(
        kind: Literal["qemu", "lxc"],
        node: str,
        vmid: int,
        target: str,
        ctx: Context,
        online: bool = True,
        confirm_token: str | None = None,
    ) -> str:
        """Migrate a QEMU VM or LXC container to another node.

        For QEMU, "online" enables live migration. LXC containers cannot be
        live-migrated: "online" maps to a restart migration (restart=1), which
        stops the container briefly.

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            kind: "qemu" or "lxc"
            node: The node name (e.g. "pve1")
            vmid: The VM/container ID (e.g. 100)
            target: The target node (e.g. "pve2")
            online: Migrate without stopping the guest (default: True;
                for LXC this means restart migration)

        Returns the task UPID for tracking the operation.
        Permission required: VM.Migrate on /vms/{vmid}
        """
        _validate_kind(kind)
        proxmox, preview = await guest_preview(node, vmid, kind, f"migrate to {target}")
        await require_confirmation(
            ctx,
            tool="guest_migrate",
            action=f"Migrate {kind} {vmid} on {node} to {target}",
            preview=preview,
            args={
                "kind": kind,
                "node": node,
                "vmid": vmid,
                "target": target,
                "online": online,
            },
            confirm_token=confirm_token,
        )

        def _run():
            target_res = guest_api(proxmox, node, kind, vmid)
            if kind == "qemu":
                return target_res.migrate.post(target=target, online=_as_int(online))
            return target_res.migrate.post(target=target, restart=_as_int(online))

        upid = await anyio.to_thread.run_sync(_run)
        return task_json(upid, "migrate", kind, vmid, node, target=target)

    @mcp.tool(title="Convert guest to template", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_VMS_ALLOCATE)
    async def guest_convert_to_template(
        kind: Literal["qemu", "lxc"],
        node: str,
        vmid: int,
        ctx: Context,
        confirm_token: str | None = None,
    ) -> str:
        """Convert a QEMU VM or LXC container to a template.

        This is irreversible: the guest becomes a template and can no longer be
        used as a normal guest.

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            kind: "qemu" or "lxc"
            node: The node name (e.g. "pve1")
            vmid: The VM/container ID (e.g. 100)

        Returns the task UPID for tracking the operation.
        Permission required: VM.Allocate on /vms/{vmid}
        """
        _validate_kind(kind)
        proxmox, preview = await guest_preview(node, vmid, kind, "convert to template")
        preview["warning"] = "IRREVERSIBLE: the guest becomes a template"
        await require_confirmation(
            ctx,
            tool="guest_convert_to_template",
            action=f"Convert {kind} {vmid} on {node} to a template",
            preview=preview,
            args={"kind": kind, "node": node, "vmid": vmid},
            confirm_token=confirm_token,
        )
        upid = await anyio.to_thread.run_sync(
            lambda: guest_api(proxmox, node, kind, vmid).template.post()
        )
        return task_json(upid, "template", kind, vmid, node)

    @mcp.tool(title="Delete guest", annotations=destructive(idempotent=False))
    @handle_proxmox_error(_VMS_ALLOCATE)
    async def guest_delete(
        kind: Literal["qemu", "lxc"],
        node: str,
        vmid: int,
        ctx: Context,
        purge: bool = True,
        destroy_unreferenced_disks: bool = True,
        confirm_token: str | None = None,
    ) -> str:
        """Delete a QEMU VM or LXC container and its disks.

        Destructive: requires user confirmation (elicitation or confirm_token).

        Args:
            kind: "qemu" or "lxc"
            node: The node name (e.g. "pve1")
            vmid: The VM/container ID (e.g. 100)
            purge: Remove the guest from all related configurations (default: True)
            destroy_unreferenced_disks: Also destroy disks not referenced in the config
                (default: True)

        Returns the task UPID for tracking the operation.
        Permission required: VM.Allocate on /vms/{vmid}
        """
        _validate_kind(kind)
        proxmox, preview = await guest_preview(node, vmid, kind, "delete")
        if preview["status"] == "running":
            raise ProxmoxError(f"Guest {vmid} on {node} is running; stop it first.")

        def _protection():
            try:
                config = guest_api(proxmox, node, kind, vmid).config.get()
            except (ResourceException, requests.RequestException):
                return None
            return config.get("protection") if isinstance(config, dict) else None

        preview["protection"] = await anyio.to_thread.run_sync(_protection)
        preview["warning"] = "PERMANENT: all disks are destroyed"
        await require_confirmation(
            ctx,
            tool="guest_delete",
            action=f"Delete {kind} {vmid} on {node}",
            preview=preview,
            args={
                "kind": kind,
                "node": node,
                "vmid": vmid,
                "purge": purge,
                "destroy_unreferenced_disks": destroy_unreferenced_disks,
            },
            confirm_token=confirm_token,
        )
        upid = await anyio.to_thread.run_sync(
            lambda: guest_api(proxmox, node, kind, vmid).delete(
                purge=_as_int(purge),
                **{"destroy-unreferenced-disks": _as_int(destroy_unreferenced_disks)},
            )
        )
        return task_json(upid, "delete", kind, vmid, node)
