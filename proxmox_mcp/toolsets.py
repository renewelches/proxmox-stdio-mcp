"""Toolset groups and PROXMOX_MCP_TOOLSETS parsing.

A toolset is a named set of the modules registered on the MCP server. The
`PROXMOX_MCP_TOOLSETS` environment variable selects which groups are
registered at startup; `core` is always on.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from mcp.server.mcpserver.tools import Tool

from proxmox_mcp.resources import cluster, guest_basics, guests, infra, nodes
from proxmox_mcp.tools import api, lifecycle, tasks, updates
from proxmox_mcp.tools import guests as guest_tools
from proxmox_mcp.tools import infra as infra_tools

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer


class ConfigError(Exception):
    """Raised when PROXMOX_MCP_TOOLSETS names an unknown toolset."""


GROUPS: dict[str, list[Callable[[MCPServer], None]]] = {
    "core": [nodes.register, cluster.register, guest_basics.register, tasks.register],
    "power": [lifecycle.register],
    "guests": [guests.register, guest_tools.register],
    "infra": [infra.register, infra_tools.register],
    "updates": [updates.register],
    "api": [api.register],
}

_VALID_NAMES = sorted(GROUPS) + ["all"]


def parse_toolsets(value: str | None) -> set[str]:
    """Parse PROXMOX_MCP_TOOLSETS into the set of groups to register.

    None, empty or "all" (after strip) select every group. Otherwise split on
    commas, strip, lowercase and drop empty items. Unknown names raise
    ConfigError. "core" is always added.
    """
    if value is None:
        return set(GROUPS)
    value = value.strip()
    if not value or value.lower() == "all":
        return set(GROUPS)
    names: set[str] = set()
    unknown: list[str] = []
    saw_all = False
    for item in value.split(","):
        item = item.strip().lower()
        if not item:
            continue
        if item == "all":
            saw_all = True
            continue
        if item in GROUPS:
            names.add(item)
        else:
            unknown.append(item)
    if unknown:
        raise ConfigError(
            f"Unknown toolset(s): {', '.join(sorted(unknown))}. Valid: {', '.join(_VALID_NAMES)}"
        )
    if saw_all:
        return set(GROUPS)
    names.add("core")
    return names


def registered_tools(mcp: MCPServer) -> list[Tool]:
    """List the registered tools synchronously.

    MCPServer has no public sync list_tools(); this relies on the SDK's
    ToolManager, so it is pinned to the mcp 2.x line (<3).
    """
    return mcp._tool_manager.list_tools()


def registered_tool_names(mcp: MCPServer) -> set[str]:
    """Names of the tools currently registered on the server."""
    return {tool.name for tool in registered_tools(mcp)}
