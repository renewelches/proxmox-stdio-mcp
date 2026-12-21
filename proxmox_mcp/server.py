"""Proxmox MCP Server — STDIO-based MCP server for the Proxmox VE API."""

from importlib.metadata import version

from mcp.server.mcpserver import MCPServer

from proxmox_mcp import prompts
from proxmox_mcp.resources import cluster, guests, lxc, nodes, qemu
from proxmox_mcp.resources import infra as infra_resources
from proxmox_mcp.tools import api, lifecycle, tasks, updates
from proxmox_mcp.tools import guests as guest_tools
from proxmox_mcp.tools import infra as infra_tools

# Report the installed package version, so pyproject.toml stays the single source.
mcp = MCPServer("Proxmox MCP Server", version=version("proxmox-mcp"))

# Register all resources and tools
nodes.register(mcp)
lxc.register(mcp)
qemu.register(mcp)
cluster.register(mcp)
guests.register(mcp)
infra_resources.register(mcp)
lifecycle.register(mcp)
guest_tools.register(mcp)
infra_tools.register(mcp)
updates.register(mcp)
tasks.register(mcp)
api.register(mcp)
prompts.register(mcp)


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
