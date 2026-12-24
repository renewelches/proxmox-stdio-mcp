"""Proxmox MCP Server — STDIO-based MCP server for the Proxmox VE API."""

import os
import sys
from importlib.metadata import version

from mcp.server.mcpserver import MCPServer

from proxmox_mcp import prompts
from proxmox_mcp.confirm import read_only_enabled
from proxmox_mcp.toolsets import (
    GROUPS,
    ConfigError,
    parse_toolsets,
    registered_tool_names,
    registered_tools,
)


def create_server() -> MCPServer:
    """Build the MCP server from the environment.

    Registers the toolset groups selected by PROXMOX_MCP_TOOLSETS ("core" is
    always on). In read-only mode (PROXMOX_MCP_READ_ONLY set), tools whose
    annotations are not read-only are not registered at all; resources are
    kept, since they are reads.
    """
    groups = parse_toolsets(os.environ.get("PROXMOX_MCP_TOOLSETS"))
    mcp = MCPServer("Proxmox MCP Server", version=version("proxmox-mcp"))
    for name in GROUPS:
        if name in groups:
            for register in GROUPS[name]:
                register(mcp)
    if read_only_enabled():
        for tool in registered_tools(mcp):
            annotations = tool.annotations
            if annotations is None or annotations.read_only_hint is not True:
                mcp.remove_tool(tool.name)
    prompts.register(mcp, registered_tool_names(mcp))
    return mcp


def main():
    try:
        server = create_server()
    except ConfigError as exc:
        print(f"proxmox-mcp: {exc}", file=sys.stderr)
        sys.exit(2)
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
