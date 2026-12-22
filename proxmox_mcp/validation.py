"""Shared validation helpers for resources and tools."""

import re

from proxmox_mcp.errors import ProxmoxError

PATH_PIECE_RE = re.compile(r"^[A-Za-z0-9_.:\-]+$")
NODE_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
CONFIG_KEY_RE = re.compile(r"^[A-Za-z0-9_\-]+$")
VMID_RE = re.compile(r"^[0-9]+$")


def validate_kind(kind: str) -> str:
    """Validate a guest kind ("qemu" or "lxc") and return it."""
    if kind not in ("qemu", "lxc"):
        raise ProxmoxError(f"Invalid guest kind {kind!r}: expected 'qemu' or 'lxc'")
    return kind


def validate_path_piece(value: str, what: str) -> str:
    """Validate a path piece (storage, iface, sid, service, node, ...)."""
    if not isinstance(value, str) or not PATH_PIECE_RE.fullmatch(value):
        raise ProxmoxError(
            f"Invalid {what} {value!r}: allowed characters are letters, digits, "
            "underscore, dot, colon and hyphen"
        )
    return value


def validate_config_keys(options: dict, what: str = "options") -> None:
    """Validate that every key in a user-supplied options/rule dict is safe."""
    if not isinstance(options, dict):
        raise ProxmoxError(f"Invalid {what}: expected a dict")
    for key in options:
        if not isinstance(key, str) or not CONFIG_KEY_RE.fullmatch(key):
            raise ProxmoxError(
                f"Invalid {what} key {key!r}: allowed characters are letters, digits, "
                "underscore and hyphen"
            )


def _parse_firewall_target(scope: str, target: str):
    """Validate a (scope, target) pair for firewall endpoints.

    Returns (kind, node, vmid) where kind is one of "cluster", "node", "qemu",
    "lxc". For cluster scope, target must be the literal "-". For node scope,
    target is the node name. For qemu/lxc, target is "<node>:<vmid>".
    """
    scope = (scope or "").strip().lower()
    if scope not in ("cluster", "node", "qemu", "lxc"):
        raise ProxmoxError(
            f"Invalid firewall scope {scope!r}: expected 'cluster', 'node', 'qemu' or 'lxc'"
        )
    if scope == "cluster":
        if target != "-":
            raise ProxmoxError('For scope "cluster", target must be "-"')
        return "cluster", None, None
    if scope == "node":
        if not isinstance(target, str) or not NODE_RE.fullmatch(target):
            raise ProxmoxError(
                f"Invalid node {target!r}: allowed characters are letters, digits, "
                "underscore, dot and hyphen"
            )
        return "node", target, None
    if not isinstance(target, str) or ":" not in target:
        raise ProxmoxError(
            f"Invalid target {target!r} for scope {scope!r}: expected '<node>:<vmid>'"
        )
    node, vmid = target.split(":", 1)
    if not NODE_RE.fullmatch(node):
        raise ProxmoxError(
            f"Invalid node {node!r}: allowed characters are letters, digits, "
            "underscore, dot and hyphen"
        )
    if not VMID_RE.fullmatch(vmid):
        raise ProxmoxError(f"Invalid vmid {vmid!r}: expected digits")
    return scope, node, int(vmid)


def validate_firewall_target(scope: str, target: str) -> None:
    """Validate a (scope, target) pair for firewall endpoints."""
    _parse_firewall_target(scope, target)


def _firewall_base(proxmox, scope: str, target: str):
    """Return the proxmoxer resource for the firewall base path of (scope, target).

    cluster: /cluster/firewall
    node:    /nodes/{node}/firewall
    guest:   /nodes/{node}/{kind}/{vmid}/firewall
    """
    kind, node, vmid = _parse_firewall_target(scope, target)
    if kind == "cluster":
        return proxmox.cluster.firewall
    if kind == "node":
        return proxmox.nodes(node).firewall
    if kind == "qemu":
        return proxmox.nodes(node).qemu(vmid).firewall
    return proxmox.nodes(node).lxc(vmid).firewall


def as_int(value: bool) -> int:
    """Convert a boolean parameter value to 0/1, as Proxmox expects."""
    return 1 if value else 0


def coerce_bools(params: dict) -> dict:
    """Convert boolean parameter values to 0/1, as Proxmox expects."""
    return {k: (as_int(v) if isinstance(v, bool) else v) for k, v in params.items()}
