"""Import the server and check its registrations without contacting Proxmox.

Catches dependency breakage (e.g. an incompatible mcp release), enforces the
dual-registration rule (every resource must also be exposed as a tool),
checks that the server reports the installed package version, and checks
that Proxmox errors reach the client instead of MCPServer's generic
"Error executing tool" message.

Also checks that every tool carries a title and annotations with an explicit
read_only_hint or destructive_hint, that destructive tools carry a
confirm_token property, that the token flow refuses to act before
confirmation, that the elicitation path cancels/accepts correctly, and that
PROXMOX_MCP_READ_ONLY refuses mutating tools.
"""

import asyncio
import os
import re
import sys
from importlib.metadata import version
from unittest.mock import MagicMock

import mcp.types as types
from mcp import Client
from mcp.types import TextContent
from proxmoxer.core import ResourceException

import proxmox_mcp.guests as guests
import proxmox_mcp.resources.nodes as nodes
from proxmox_mcp.server import mcp


def _forbidden() -> None:
    raise ResourceException(403, "Forbidden", "Permission check failed")


def _fake_proxmox():
    """A fake ProxmoxAPI for the token-flow checks."""
    counter = {"stops": 0}

    def _node(_node_name):
        node = MagicMock(name=f"node({_node_name})")

        def _vmid(vmid):
            vm = MagicMock(name=f"qemu({vmid})")
            vm.status.current.get.return_value = {"name": "t", "status": "running"}

            def _stop():
                counter["stops"] += 1
                return "UPID:fake"

            vm.status.stop.post.side_effect = _stop
            return vm

        node.qemu.side_effect = _vmid
        node.status.current.get.return_value = {"name": "t", "status": "running"}
        return node

    fake = MagicMock(name="proxmox")
    fake.nodes.side_effect = _node
    return fake, counter


async def _text(result) -> str:
    return " ".join(c.text for c in result.content if isinstance(c, TextContent))


async def _run() -> int:
    tools = {t.name: t for t in await mcp.list_tools()}
    resources = {r.name for r in await mcp.list_resources()}
    resources |= {r.name for r in await mcp.list_resource_templates()}

    if not tools or not resources:
        print("error: server registered no tools or no resources", file=sys.stderr)
        return 1

    missing = sorted(resources - set(tools))
    if missing:
        print(f"error: resources not also registered as tools: {missing}", file=sys.stderr)
        return 1

    # Annotations: every tool has a title and explicit read/destructive hint.
    for name, tool in tools.items():
        if not tool.title:
            print(f"error: tool {name} has no title", file=sys.stderr)
            return 1
        annotations = tool.annotations
        if annotations is None:
            print(f"error: tool {name} has no annotations", file=sys.stderr)
            return 1
        if annotations.read_only_hint is None and annotations.destructive_hint is None:
            print(
                f"error: tool {name} annotations set neither read_only_hint nor destructive_hint",
                file=sys.stderr,
            )
            return 1
        props = (tool.input_schema or {}).get("properties", {})
        if annotations.destructive_hint and "confirm_token" not in props:
            print(f"error: destructive tool {name} lacks confirm_token", file=sys.stderr)
            return 1
        if "ctx" in props:
            print(f"error: tool {name} exposes ctx in its input schema", file=sys.stderr)
            return 1

    # Version + error-surfacing check (unchanged behaviour).
    nodes.create_proxmox_client = _forbidden
    async with Client(mcp) as client:
        info = client.server_info
        result = await client.call_tool("get_node_status", {"node": "pve"})
    expected = version("proxmox-mcp")
    reported = info.version if info else None
    if reported != expected:
        print(
            f"error: server reports version {reported!r}, package is {expected!r}",
            file=sys.stderr,
        )
        return 1
    text = await _text(result)
    if not (result.is_error and "Sys.Audit" in text):
        print(f"error: permission message did not reach the client: {text!r}", file=sys.stderr)
        return 1

    # Token flow (client without elicitation).
    fake, counter = _fake_proxmox()
    guests.create_proxmox_client = lambda: fake
    token = None
    async with Client(mcp) as client:
        result = await client.call_tool("vm_stop", {"node": "pve", "vmid": 100})
        text = await _text(result)
        if not (result.is_error and "CONFIRMATION REQUIRED" in text):
            print(f"error: vm_stop did not require confirmation: {text!r}", file=sys.stderr)
            return 1
        if counter["stops"] != 0:
            print("error: vm_stop touched Proxmox before confirmation", file=sys.stderr)
            return 1
        match = re.search(r"confirm_token='([^']+)'", text)
        if not match:
            print(f"error: no confirm token in message: {text!r}", file=sys.stderr)
            return 1
        token = match.group(1)

        result = await client.call_tool(
            "vm_stop", {"node": "pve", "vmid": 100, "confirm_token": token}
        )
        text = await _text(result)
        if result.is_error:
            print(f"error: confirmed vm_stop failed: {text!r}", file=sys.stderr)
            return 1
        if counter["stops"] != 1:
            print("error: confirmed vm_stop did not run", file=sys.stderr)
            return 1

        result = await client.call_tool(
            "vm_stop", {"node": "pve", "vmid": 100, "confirm_token": token}
        )
        if not result.is_error:
            print("error: reused confirm token was accepted", file=sys.stderr)
            return 1

        result = await client.call_tool("vm_stop", {"node": "pve", "vmid": 100})
        text = await _text(result)
        match = re.search(r"confirm_token='([^']+)'", text)
        if not match:
            print(f"error: no confirm token for mismatch check: {text!r}", file=sys.stderr)
            return 1
        token2 = match.group(1)
        result = await client.call_tool(
            "vm_stop", {"node": "pve", "vmid": 101, "confirm_token": token2}
        )
        if not result.is_error:
            print("error: token for vmid 100 was accepted for vmid 101", file=sys.stderr)
            return 1
        if counter["stops"] != 1:
            print("error: mismatched token ran the stop", file=sys.stderr)
            return 1

    # Elicitation path.
    async def decline(_context, _params):
        return types.ElicitResult(action="decline")

    async def accept(_context, _params):
        return types.ElicitResult(action="accept", content={"confirm": True})

    guests.create_proxmox_client = lambda: fake
    async with Client(mcp, elicitation_callback=decline, mode="legacy") as client:
        result = await client.call_tool("vm_stop", {"node": "pve", "vmid": 100})
        text = await _text(result)
        if not (result.is_error and "Cancelled" in text):
            print(f"error: declined elicitation was not refused: {text!r}", file=sys.stderr)
            return 1
        if counter["stops"] != 1:
            print("error: declined elicitation touched Proxmox", file=sys.stderr)
            return 1

    async with Client(mcp, elicitation_callback=accept, mode="legacy") as client:
        result = await client.call_tool("vm_stop", {"node": "pve", "vmid": 100})
        text = await _text(result)
        if result.is_error:
            print(f"error: accepted elicitation failed: {text!r}", file=sys.stderr)
            return 1
        if counter["stops"] != 2:
            print("error: accepted elicitation did not run the stop", file=sys.stderr)
            return 1

    # PROXMOX_MCP_READ_ONLY refuses mutating tools.
    os.environ["PROXMOX_MCP_READ_ONLY"] = "true"
    try:
        async with Client(mcp) as client:
            result = await client.call_tool("vm_start", {"node": "pve", "vmid": 100})
            if not result.is_error:
                print(
                    "error: vm_start was not refused under PROXMOX_MCP_READ_ONLY", file=sys.stderr
                )
                return 1
    finally:
        os.environ.pop("PROXMOX_MCP_READ_ONLY", None)

    print(
        f"ok: version {expected}, {len(tools)} tools, {len(resources)} resources, "
        "errors surface, confirm guard ok"
    )
    return 0


async def main() -> int:
    return await _run()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
