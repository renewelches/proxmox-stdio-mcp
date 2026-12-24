"""Import the server and check its registrations without contacting Proxmox.

Catches dependency breakage (e.g. an incompatible mcp release), enforces the
dual-registration rule (every resource must also be exposed as a tool),
checks that the server reports the installed package version, and checks
that Proxmox errors reach the client instead of MCPServer's generic
"Error executing tool" message.

Also checks that every tool carries a title and annotations with an explicit
read_only_hint or destructive_hint, that destructive tools carry a
confirm_token property, that the token flow refuses to act before
confirmation, that the elicitation path cancels/accepts correctly, that
PROXMOX_MCP_READ_ONLY refuses mutating tools, and that the workflow prompts
are registered, render, and only name registered tools.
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
import proxmox_mcp.resources.guest_basics as guest_basics
import proxmox_mcp.resources.guests as resources_guests
import proxmox_mcp.resources.infra as resources_infra
import proxmox_mcp.resources.nodes as nodes
import proxmox_mcp.tools.api as api_module
import proxmox_mcp.tools.guests as tools_guests
import proxmox_mcp.tools.infra as tools_infra
from proxmox_mcp.prompts import PROMPT_TOOLS
from proxmox_mcp.safety import redact
from proxmox_mcp.schema import match_path
from proxmox_mcp.server import create_server
from proxmox_mcp.toolsets import ConfigError, registered_tool_names

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "apidoc_min.js")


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
    fake.get.return_value = {"data": "ok"}
    fake.delete.return_value = "UPID:fake"
    fake.post.return_value = "UPID:fake"
    return fake, counter


def _fake_guest_proxmox():
    """A fake ProxmoxAPI for the guest-management checks."""
    counter = {"config_put": 0, "snapshot_delete": 0, "delete": 0, "post": 0}

    def _node(_node_name):
        node = MagicMock(name=f"node({_node_name})")

        def _post(**kwargs):
            counter["post"] += 1
            return "UPID:fake"

        node.qemu.post.side_effect = _post
        node.lxc.post.side_effect = _post

        def _vmid(vmid):
            vm = MagicMock(name=f"qemu({vmid})")
            vm.status.current.get.return_value = {"name": "t", "status": "running"}

            def _config_put(**kwargs):
                counter["config_put"] += 1
                return "UPID:fake"

            vm.config.put.side_effect = _config_put

            snap = MagicMock(name="snapshot")

            def _snap_delete(**kwargs):
                counter["snapshot_delete"] += 1
                return "UPID:fake"

            snap.delete.side_effect = _snap_delete
            vm.snapshot.side_effect = lambda _snapname: snap

            def _delete(**kwargs):
                counter["delete"] += 1
                return "UPID:fake"

            vm.delete.side_effect = _delete
            return vm

        node.qemu.side_effect = _vmid
        return node

    fake = MagicMock(name="proxmox")
    fake.nodes.side_effect = _node
    return fake, counter


def _fake_infra_proxmox():
    """A fake ProxmoxAPI for the cluster infrastructure checks."""
    counter = {"status_post": 0, "storage_post": 0}

    def _node(_node_name):
        node = MagicMock(name=f"node({_node_name})")

        def _status_post(**kwargs):
            counter["status_post"] += 1
            return "UPID:fake"

        node.status.post.side_effect = _status_post
        node.qemu.get.return_value = [{"vmid": 100, "name": "web", "status": "running"}]
        node.lxc.get.return_value = []
        node.subscription.get.return_value = {"key": "pve2c-abc", "status": "active"}
        node.network.get.return_value = {"changes": {"eth0": {"type": "bridge"}}}
        return node

    def _storage_post(**kwargs):
        counter["storage_post"] += 1
        return "UPID:fake"

    fake = MagicMock(name="infra_proxmox")
    fake.nodes.side_effect = _node
    fake.storage.post.side_effect = _storage_post
    return fake, counter


async def _text(result) -> str:
    return " ".join(c.text for c in result.content if isinstance(c, TextContent))


async def _run() -> int:
    mcp = create_server()
    tools = {t.name: t for t in await mcp.list_tools()}
    resources = {r.name for r in await mcp.list_resources()}
    resources |= {r.name for r in await mcp.list_resource_templates()}

    if not tools or not resources:
        print("error: server registered no tools or no resources", file=sys.stderr)
        return 1

    # The default server (toolsets unset, read-only unset) registers the full set.
    if len(tools) != 81:
        print(f"error: expected 81 tools, got {len(tools)}", file=sys.stderr)
        return 1
    if len(resources) != 39:
        print(f"error: expected 39 resources, got {len(resources)}", file=sys.stderr)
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

    # Workflow prompts: registered, renderable, only name registered tools,
    # and mutating prompts carry the confirmation rules.
    sample_prompts = {
        "cluster_health_check": {},
        "safe_guest_update": {"node": "pve1", "vmid": "100", "kind": "qemu"},
        "snapshot_before_change": {
            "node": "pve1",
            "vmid": "100",
            "kind": "qemu",
            "change": "disk resize",
        },
        "migrate_guest": {"node": "pve1", "vmid": "100", "target": "pve2", "kind": "qemu"},
        "backup_and_restore_test": {
            "node": "pve1",
            "vmid": "100",
            "kind": "qemu",
            "storage": "local",
        },
        "capacity_report": {},
        "troubleshoot_guest": {"node": "pve1", "vmid": "100", "kind": "qemu"},
    }
    mutating_prompts = {
        "safe_guest_update",
        "snapshot_before_change",
        "migrate_guest",
        "backup_and_restore_test",
    }
    prompt_names = {p.name for p in await mcp.list_prompts()}
    missing_prompts = sorted(set(sample_prompts) - prompt_names)
    if missing_prompts:
        print(f"error: prompts not registered: {missing_prompts}", file=sys.stderr)
        return 1
    if len(prompt_names) != 7:
        print(f"error: expected 7 prompts, got {len(prompt_names)}", file=sys.stderr)
        return 1
    tool_names = set(tools)
    prompt_word = re.compile(
        r"\b(?:get|guest|vm|lxc|node|api|storage|firewall|ha|acl|list|refresh)_[a-z_]+\b"
    )
    for prompt_name, args in sample_prompts.items():
        prompt_result = await mcp.get_prompt(prompt_name, args)
        if not isinstance(prompt_result, types.GetPromptResult):
            print(
                f"error: prompt {prompt_name} returned {type(prompt_result).__name__}",
                file=sys.stderr,
            )
            return 1
        prompt_text = "\n".join(getattr(m.content, "text", "") for m in prompt_result.messages)
        invented = sorted({w for w in prompt_word.findall(prompt_text) if w not in tool_names})
        if invented:
            print(
                f"error: prompt {prompt_name} names unregistered tools: {invented}",
                file=sys.stderr,
            )
            return 1
        # The prompt's declared tools must cover every name it renders.
        declared = PROMPT_TOOLS.get(prompt_name)
        if declared is None:
            print(f"error: prompt {prompt_name} has no PROMPT_TOOLS entry", file=sys.stderr)
            return 1
        undeclared = sorted(set(prompt_word.findall(prompt_text)) - declared)
        if undeclared:
            print(
                f"error: prompt {prompt_name} renders tools it does not declare: {undeclared}",
                file=sys.stderr,
            )
            return 1
        if prompt_name in mutating_prompts and "CONFIRMATION REQUIRED" not in prompt_text:
            print(
                f"error: prompt {prompt_name} is missing CONFIRMATION REQUIRED",
                file=sys.stderr,
            )
            return 1

    # Token flow (client without elicitation).
    fake, counter = _fake_proxmox()
    guests.create_proxmox_client = lambda: fake
    api_module.create_proxmox_client = lambda: fake
    token = None
    async with Client(mcp) as client:
        result = await client.call_tool(
            "guest_power_off", {"node": "pve", "vmid": 100, "kind": "qemu", "action": "stop"}
        )
        text = await _text(result)
        if not (result.is_error and "CONFIRMATION REQUIRED" in text):
            print(
                f"error: guest_power_off did not require confirmation: {text!r}",
                file=sys.stderr,
            )
            return 1
        if counter["stops"] != 0:
            print("error: guest_power_off touched Proxmox before confirmation", file=sys.stderr)
            return 1
        match = re.search(r"confirm_token='([^']+)'", text)
        if not match:
            print(f"error: no confirm token in message: {text!r}", file=sys.stderr)
            return 1
        token = match.group(1)

        result = await client.call_tool(
            "guest_power_off",
            {"node": "pve", "vmid": 100, "kind": "qemu", "action": "stop", "confirm_token": token},
        )
        text = await _text(result)
        if result.is_error:
            print(f"error: confirmed guest_power_off failed: {text!r}", file=sys.stderr)
            return 1
        if counter["stops"] != 1:
            print("error: confirmed guest_power_off did not run", file=sys.stderr)
            return 1

        result = await client.call_tool(
            "guest_power_off",
            {"node": "pve", "vmid": 100, "kind": "qemu", "action": "stop", "confirm_token": token},
        )
        if not result.is_error:
            print("error: reused confirm token was accepted", file=sys.stderr)
            return 1

        result = await client.call_tool(
            "guest_power_off", {"node": "pve", "vmid": 100, "kind": "qemu", "action": "stop"}
        )
        text = await _text(result)
        match = re.search(r"confirm_token='([^']+)'", text)
        if not match:
            print(f"error: no confirm token for mismatch check: {text!r}", file=sys.stderr)
            return 1
        token2 = match.group(1)
        result = await client.call_tool(
            "guest_power_off",
            {"node": "pve", "vmid": 101, "kind": "qemu", "action": "stop", "confirm_token": token2},
        )
        if not result.is_error:
            print("error: token for vmid 100 was accepted for vmid 101", file=sys.stderr)
            return 1
        if counter["stops"] != 1:
            print("error: mismatched token ran the stop", file=sys.stderr)
            return 1

        # A token issued for shutdown is refused when replayed for a stop.
        result = await client.call_tool(
            "guest_power_off",
            {"node": "pve", "vmid": 100, "kind": "qemu", "action": "shutdown"},
        )
        text = await _text(result)
        if not (result.is_error and "CONFIRMATION REQUIRED" in text):
            print(
                f"error: guest_power_off shutdown did not require confirmation: {text!r}",
                file=sys.stderr,
            )
            return 1
        match = re.search(r"confirm_token='([^']+)'", text)
        if not match:
            print(f"error: no confirm token for shutdown check: {text!r}", file=sys.stderr)
            return 1
        shutdown_token = match.group(1)
        stops_before = counter["stops"]
        result = await client.call_tool(
            "guest_power_off",
            {
                "node": "pve",
                "vmid": 100,
                "kind": "qemu",
                "action": "stop",
                "confirm_token": shutdown_token,
            },
        )
        if not result.is_error:
            print("error: shutdown token was accepted for a stop", file=sys.stderr)
            return 1
        if counter["stops"] != stops_before:
            print("error: stop replay with a shutdown token touched Proxmox", file=sys.stderr)
            return 1

    # Elicitation path.
    async def decline(_context, _params):
        return types.ElicitResult(action="decline")

    async def accept(_context, _params):
        return types.ElicitResult(action="accept", content={"confirm": True})

    guests.create_proxmox_client = lambda: fake
    api_module.create_proxmox_client = lambda: fake
    async with Client(mcp, elicitation_callback=decline, mode="legacy") as client:
        result = await client.call_tool(
            "guest_power_off", {"node": "pve", "vmid": 100, "kind": "qemu", "action": "stop"}
        )
        text = await _text(result)
        if not (result.is_error and "Cancelled" in text):
            print(f"error: declined elicitation was not refused: {text!r}", file=sys.stderr)
            return 1
        if counter["stops"] != 1:
            print("error: declined elicitation touched Proxmox", file=sys.stderr)
            return 1

    async with Client(mcp, elicitation_callback=accept, mode="legacy") as client:
        result = await client.call_tool(
            "guest_power_off", {"node": "pve", "vmid": 100, "kind": "qemu", "action": "stop"}
        )
        text = await _text(result)
        if result.is_error:
            print(f"error: accepted elicitation failed: {text!r}", file=sys.stderr)
            return 1
        if counter["stops"] != 2:
            print("error: accepted elicitation did not run the stop", file=sys.stderr)
            return 1

    # kind="bogus" is rejected before any client is created.
    client_calls = {"n": 0}

    def _counting_client():
        client_calls["n"] += 1
        return fake

    guests.create_proxmox_client = _counting_client
    guest_basics.create_proxmox_client = _counting_client
    async with Client(mcp) as client:
        result = await client.call_tool(
            "guest_power_off",
            {"node": "pve", "vmid": 100, "kind": "bogus", "action": "stop"},
        )
        text = await _text(result)
        if not (result.is_error and "bogus" in text):
            print(
                f"error: guest_power_off with kind=bogus was not refused: {text!r}",
                file=sys.stderr,
            )
            return 1
        result = await client.call_tool(
            "get_guest_status", {"node": "pve", "kind": "bogus", "vmid": "100"}
        )
        text = await _text(result)
        if not (result.is_error and "bogus" in text):
            print(
                f"error: get_guest_status with kind=bogus was not refused: {text!r}",
                file=sys.stderr,
            )
            return 1
        if client_calls["n"] != 0:
            print(
                f"error: kind validation created a client {client_calls['n']} time(s)",
                file=sys.stderr,
            )
            return 1

    # Guest management checks (fake proxmox, no network).
    guest_fake, guest_counter = _fake_guest_proxmox()
    guests.create_proxmox_client = lambda: guest_fake
    resources_guests.create_proxmox_client = lambda: guest_fake
    tools_guests.create_proxmox_client = lambda: guest_fake
    async with Client(mcp) as client:
        # guest_config_set: memory change needs no confirmation, PUT called once.
        result = await client.call_tool(
            "guest_config_set",
            {"kind": "qemu", "node": "pve", "vmid": 100, "changes": {"memory": 4096}},
        )
        text = await _text(result)
        if result.is_error:
            print(f"error: guest_config_set failed: {text!r}", file=sys.stderr)
            return 1
        if guest_counter["config_put"] != 1:
            print(
                f"error: guest_config_set PUT not called once: {guest_counter['config_put']}",
                file=sys.stderr,
            )
            return 1

        # guest_config_set: net change requires confirmation, PUT not called.
        result = await client.call_tool(
            "guest_config_set",
            {
                "kind": "qemu",
                "node": "pve",
                "vmid": 100,
                "changes": {"net0": "virtio=AA:BB:CC:DD:EE:FF"},
            },
        )
        text = await _text(result)
        if not (result.is_error and "CONFIRMATION REQUIRED" in text):
            print(
                f"error: guest_config_set net change did not require confirmation: {text!r}",
                file=sys.stderr,
            )
            return 1
        if guest_counter["config_put"] != 1:
            print(
                f"error: guest_config_set net change touched Proxmox: "
                f"{guest_counter['config_put']}",
                file=sys.stderr,
            )
            return 1

        # guest_config_set: explicit delete requires confirmation, PUT not called.
        result = await client.call_tool(
            "guest_config_set",
            {
                "kind": "qemu",
                "node": "pve",
                "vmid": 100,
                "changes": {"memory": 4096},
                "delete": ["scsi1"],
            },
        )
        text = await _text(result)
        if not (result.is_error and "CONFIRMATION REQUIRED" in text):
            print(
                f"error: guest_config_set delete did not require confirmation: {text!r}",
                file=sys.stderr,
            )
            return 1
        if guest_counter["config_put"] != 1:
            print(
                f"error: guest_config_set delete touched Proxmox: {guest_counter['config_put']}",
                file=sys.stderr,
            )
            return 1

        # guest_config_set: changes-key delete requires confirmation, PUT not called.
        result = await client.call_tool(
            "guest_config_set",
            {
                "kind": "qemu",
                "node": "pve",
                "vmid": 100,
                "changes": {"delete": "scsi1"},
            },
        )
        text = await _text(result)
        if not (result.is_error and "CONFIRMATION REQUIRED" in text):
            print(
                f"error: guest_config_set changes-key delete did not require confirmation: "
                f"{text!r}",
                file=sys.stderr,
            )
            return 1
        if guest_counter["config_put"] != 1:
            print(
                f"error: guest_config_set changes-key delete touched Proxmox: "
                f"{guest_counter['config_put']}",
                file=sys.stderr,
            )
            return 1

        # guest_create with a restore-style option is rejected, zero POST calls.
        post_before = guest_counter["post"]
        result = await client.call_tool(
            "guest_create",
            {"kind": "qemu", "node": "pve", "vmid": 100, "options": {"force": 1}},
        )
        text = await _text(result)
        if not (result.is_error and "guest_restore" in text):
            print(f"error: guest_create with force was not rejected: {text!r}", file=sys.stderr)
            return 1
        if guest_counter["post"] != post_before:
            print(
                f"error: guest_create force rejection touched Proxmox: {guest_counter['post']}",
                file=sys.stderr,
            )
            return 1

        # guest_snapshot_delete: token flow (preview, zero calls; then the token, one call).
        result = await client.call_tool(
            "guest_snapshot_delete",
            {"kind": "qemu", "node": "pve", "vmid": 100, "snapname": "snap1"},
        )
        text = await _text(result)
        if not (result.is_error and "CONFIRMATION REQUIRED" in text):
            print(
                f"error: guest_snapshot_delete did not require confirmation: {text!r}",
                file=sys.stderr,
            )
            return 1
        if guest_counter["snapshot_delete"] != 0:
            print(
                f"error: guest_snapshot_delete touched Proxmox before "
                f"confirmation: {guest_counter['snapshot_delete']}",
                file=sys.stderr,
            )
            return 1
        match = re.search(r"confirm_token='([^']+)'", text)
        if not match:
            print(f"error: no confirm token in message: {text!r}", file=sys.stderr)
            return 1
        token = match.group(1)
        result = await client.call_tool(
            "guest_snapshot_delete",
            {
                "kind": "qemu",
                "node": "pve",
                "vmid": 100,
                "snapname": "snap1",
                "confirm_token": token,
            },
        )
        text = await _text(result)
        if result.is_error:
            print(f"error: confirmed guest_snapshot_delete failed: {text!r}", file=sys.stderr)
            return 1
        if guest_counter["snapshot_delete"] != 1:
            print(
                f"error: confirmed guest_snapshot_delete did not run: "
                f"{guest_counter['snapshot_delete']}",
                file=sys.stderr,
            )
            return 1

        # guest_delete on a running guest: error, no confirmation token issued.
        result = await client.call_tool(
            "guest_delete",
            {"kind": "qemu", "node": "pve", "vmid": 100},
        )
        text = await _text(result)
        if not result.is_error or "stop it first" not in text:
            print(
                f"error: guest_delete on a running guest was not refused: {text!r}", file=sys.stderr
            )
            return 1
        if "CONFIRMATION REQUIRED" in text:
            print(
                "error: guest_delete issued a confirmation token for a running guest",
                file=sys.stderr,
            )
            return 1

        # get_guest_rrd with a bogus timeframe: error.
        result = await client.call_tool(
            "get_guest_rrd",
            {"node": "pve", "kind": "qemu", "vmid": 100, "timeframe": "bogus"},
        )
        text = await _text(result)
        if not (result.is_error and "Invalid timeframe" in text):
            print(f"error: get_guest_rrd accepted a bogus timeframe: {text!r}", file=sys.stderr)
            return 1

    # Cluster infrastructure checks (fake proxmox, no network).
    infra_fake, infra_counter = _fake_infra_proxmox()
    resources_infra.create_proxmox_client = lambda: infra_fake
    tools_infra.create_proxmox_client = lambda: infra_fake
    async with Client(mcp) as client:
        # node_power without a token: CONFIRMATION REQUIRED, preview lists the
        # running fake guest, and the fake status POST is not called.
        result = await client.call_tool("node_power", {"node": "pve", "command": "shutdown"})
        text = await _text(result)
        if not (result.is_error and "CONFIRMATION REQUIRED" in text):
            print(f"error: node_power did not require confirmation: {text!r}", file=sys.stderr)
            return 1
        if "web" not in text:
            print(
                f"error: node_power preview did not list the running guest: {text!r}",
                file=sys.stderr,
            )
            return 1
        if infra_counter["status_post"] != 0:
            print(
                f"error: node_power touched Proxmox before confirmation: "
                f"{infra_counter['status_post']}",
                file=sys.stderr,
            )
            return 1

        # node_service_action(stop, pveproxy) is refused, no token issued.
        result = await client.call_tool(
            "node_service_action",
            {"node": "pve", "service": "pveproxy", "action": "stop"},
        )
        text = await _text(result)
        if not result.is_error or "would cut off API access" not in text:
            print(
                f"error: node_service_action stop of pveproxy was not refused: {text!r}",
                file=sys.stderr,
            )
            return 1
        if "CONFIRMATION REQUIRED" in text:
            print("error: node_service_action issued a token for pveproxy stop", file=sys.stderr)
            return 1

        # firewall_rule_delete with scope "bogus" is refused.
        result = await client.call_tool(
            "firewall_rule_delete",
            {"scope": "bogus", "target": "-", "pos": 0},
        )
        text = await _text(result)
        if not (result.is_error and "Invalid firewall scope" in text):
            print(
                f"error: firewall_rule_delete accepted a bogus scope: {text!r}",
                file=sys.stderr,
            )
            return 1

        # firewall_rule_delete with target "pve:../x" is refused.
        result = await client.call_tool(
            "firewall_rule_delete",
            {"scope": "qemu", "target": "pve:../x", "pos": 0},
        )
        text = await _text(result)
        if not result.is_error:
            print(
                f"error: firewall_rule_delete accepted a path-traversal target: {text!r}",
                file=sys.stderr,
            )
            return 1

        # get_node_subscription redacts the key.
        result = await client.call_tool("get_node_subscription", {"node": "pve"})
        text = await _text(result)
        if result.is_error:
            print(f"error: get_node_subscription failed: {text!r}", file=sys.stderr)
            return 1
        if "<redacted>" not in text or "pve2c-abc" in text:
            print(f"error: get_node_subscription did not redact the key: {text!r}", file=sys.stderr)
            return 1

        # storage_create: the preview text does not carry the password value.
        result = await client.call_tool(
            "storage_create",
            {"storage": "local-lvm", "type": "lvmthin", "options": {"password": "x"}},
        )
        text = await _text(result)
        if not (result.is_error and "CONFIRMATION REQUIRED" in text):
            print(f"error: storage_create did not require confirmation: {text!r}", file=sys.stderr)
            return 1
        if '"password": "x"' in text:
            print(f"error: storage_create preview carried the password: {text!r}", file=sys.stderr)
            return 1
        if "<redacted>" not in text:
            print(f"error: storage_create preview missing redaction: {text!r}", file=sys.stderr)
            return 1

    # Restore the previous patches for the later checks.
    guests.create_proxmox_client = lambda: fake
    guest_basics.create_proxmox_client = lambda: fake
    resources_guests.create_proxmox_client = lambda: fake
    tools_guests.create_proxmox_client = lambda: fake
    resources_infra.create_proxmox_client = lambda: fake
    tools_infra.create_proxmox_client = lambda: fake
    api_module.create_proxmox_client = lambda: fake

    # API schema checks (no network).
    os.environ["PROXMOX_APIDOC_PATH"] = FIXTURE
    try:
        # match_path round-trip.
        try:
            template, params = match_path("/nodes/pve1/qemu/100")
        except Exception as exc:
            print(f"error: match_path failed: {exc}", file=sys.stderr)
            return 1
        if template != "/nodes/{node}/qemu/{vmid}" or params != {"node": "pve1", "vmid": "100"}:
            print(f"error: match_path mismatch: {template!r} {params!r}", file=sys.stderr)
            return 1

        # redact hides both values.
        redacted = redact({"ticket": "x", "data": [{"tokenid": "a", "value": "s"}]})
        if redacted["ticket"] != "<redacted>" or redacted["data"][0]["value"] != "<redacted>":
            print(f"error: redact failed: {redacted!r}", file=sys.stderr)
            return 1
        redacted = redact({"cipassword": "x", "secret": {"a": 1}})  # noqa: S105 - fake smoke data
        if redacted["cipassword"] != "<redacted>" or redacted["secret"] != "<redacted>":  # noqa: S105 - fake smoke data
            print(f"error: redact failed for cipassword/secret: {redacted!r}", file=sys.stderr)
            return 1

        async with Client(mcp) as client:
            # api_search finds the status endpoint; denylisted paths never appear.
            result = await client.call_tool("api_search", {"query": "status"})
            text = await _text(result)
            if result.is_error or "/nodes/{node}/status" not in text:
                print(
                    f"error: api_search did not find /nodes/{{node}}/status: {text!r}",
                    file=sys.stderr,
                )
                return 1
            result = await client.call_tool("api_search", {"query": "ticket"})
            text = await _text(result)
            if "/access/ticket" in text:
                print(f"error: api_search returned a denylisted path: {text!r}", file=sys.stderr)
                return 1

            # api_get path traversal rejected.
            result = await client.call_tool("api_get", {"path": "/../etc"})
            if not result.is_error:
                print("error: api_get accepted a path traversal", file=sys.stderr)
                return 1

            # api_call to a denylisted path refused before confirmation.
            result = await client.call_tool(
                "api_call", {"method": "POST", "path": "/nodes/pve/qemu/100/agent/exec"}
            )
            text = await _text(result)
            if not (result.is_error and "Refused" in text):
                print(f"error: api_call did not refuse agent/exec: {text!r}", file=sys.stderr)
                return 1

            # Unknown parameter rejected.
            result = await client.call_tool(
                "api_get", {"path": "/nodes/pve/status", "params": {"bogus": 1}}
            )
            text = await _text(result)
            if not (result.is_error and "Unknown parameter" in text):
                print(f"error: unknown parameter not rejected: {text!r}", file=sys.stderr)
                return 1

            # Enum violation rejected before any call.
            result = await client.call_tool(
                "api_call",
                {"method": "POST", "path": "/nodes/pve/status", "params": {"command": "bogus"}},
            )
            text = await _text(result)
            if not (result.is_error and "Invalid value" in text):
                print(f"error: enum violation not rejected: {text!r}", file=sys.stderr)
                return 1

            # Path-placeholder injection and ".." refused, zero calls on the fake.
            post_before = fake.post.call_count
            result = await client.call_tool(
                "api_call",
                {
                    "method": "POST",
                    "path": "/nodes/{node}/status",
                    "params": {"node": "pve/qemu/100/agent/exec"},
                },
            )
            text = await _text(result)
            if not result.is_error:
                print(f"error: path-placeholder injection not refused: {text!r}", file=sys.stderr)
                return 1
            result = await client.call_tool(
                "api_call",
                {"method": "POST", "path": "/nodes/{node}/status", "params": {"node": ".."}},
            )
            text = await _text(result)
            if not result.is_error:
                print(f"error: path-placeholder '..' not refused: {text!r}", file=sys.stderr)
                return 1
            if fake.post.call_count != post_before:
                print("error: refused path-placeholder call touched Proxmox", file=sys.stderr)
                return 1

            # DELETE without a token: refused, delete never called.
            result = await client.call_tool(
                "api_call",
                {"method": "DELETE", "path": "/nodes/pve/qemu/100", "params": {"purge": True}},
            )
            text = await _text(result)
            if not (result.is_error and "CONFIRMATION REQUIRED" in text):
                print(f"error: DELETE did not require confirmation: {text!r}", file=sys.stderr)
                return 1
            if fake.delete.call_count != 0:
                print("error: DELETE touched Proxmox before confirmation", file=sys.stderr)
                return 1
            match = re.search(r"confirm_token='([^']+)'", text)
            if not match:
                print(f"error: no confirm token in message: {text!r}", file=sys.stderr)
                return 1
            token3 = match.group(1)

            # DELETE with the token: called once with purge=1.
            result = await client.call_tool(
                "api_call",
                {
                    "method": "DELETE",
                    "path": "/nodes/pve/qemu/100",
                    "params": {"purge": True},
                    "confirm_token": token3,
                },
            )
            text = await _text(result)
            if result.is_error:
                print(f"error: confirmed DELETE failed: {text!r}", file=sys.stderr)
                return 1
            if fake.delete.call_count != 1:
                print(
                    f"error: confirmed DELETE not called once: {fake.delete.call_count}",
                    file=sys.stderr,
                )
                return 1
            if fake.delete.call_args.args[0] != "nodes/pve/qemu/100":
                print(f"error: DELETE path mismatch: {fake.delete.call_args}", file=sys.stderr)
                return 1
            if fake.delete.call_args.kwargs.get("purge") != 1:
                print(f"error: DELETE purge mismatch: {fake.delete.call_args}", file=sys.stderr)
                return 1
    finally:
        os.environ.pop("PROXMOX_APIDOC_PATH", None)

    # PROXMOX_MCP_READ_ONLY refuses mutating tools.
    os.environ["PROXMOX_MCP_READ_ONLY"] = "true"
    try:
        async with Client(mcp) as client:
            result = await client.call_tool(
                "guest_power_on",
                {"node": "pve", "vmid": 100, "kind": "qemu", "action": "start"},
            )
            if not result.is_error:
                print(
                    "error: guest_power_on was not refused under PROXMOX_MCP_READ_ONLY",
                    file=sys.stderr,
                )
                return 1
    finally:
        os.environ.pop("PROXMOX_MCP_READ_ONLY", None)

    # Toolset / read-only matrix. Each case builds a fresh server with the env
    # set and restores the env afterwards.
    saved_toolsets = os.environ.get("PROXMOX_MCP_TOOLSETS")
    saved_read_only = os.environ.get("PROXMOX_MCP_READ_ONLY")
    matrix_lines = [
        f"unset={len(tools)} tools/{len(resources)} resources/{len(sample_prompts)} prompts"
    ]

    def _set_matrix_env(toolsets, read_only):
        if toolsets is None:
            os.environ.pop("PROXMOX_MCP_TOOLSETS", None)
        else:
            os.environ["PROXMOX_MCP_TOOLSETS"] = toolsets
        if read_only is None:
            os.environ.pop("PROXMOX_MCP_READ_ONLY", None)
        else:
            os.environ["PROXMOX_MCP_READ_ONLY"] = read_only

    async def _matrix_counts(server):
        names = registered_tool_names(server)
        resources_ = {r.name for r in await server.list_resources()}
        resources_ |= {r.name for r in await server.list_resource_templates()}
        prompts_ = await server.list_prompts()
        return names, resources_, prompts_

    def _counts_line(label, names, resources_, prompts_):
        return f"{label}={len(names)} tools/{len(resources_)} resources/{len(prompts_)} prompts"

    async def _matrix_dual_registration(label, names, resources_, prompts_):
        missing_ = sorted(resources_ - names)
        if missing_:
            print(
                f"error: {label}: resources not also registered as tools: {missing_}",
                file=sys.stderr,
            )
            return 1
        for prompt in prompts_:
            declared = PROMPT_TOOLS.get(prompt.name)
            if declared is None:
                print(
                    f"error: {label}: prompt {prompt.name} has no PROMPT_TOOLS entry",
                    file=sys.stderr,
                )
                return 1
            undeclared = sorted(declared - names)
            if undeclared:
                print(
                    f"error: {label}: prompt {prompt.name} declares "
                    f"unregistered tools: {undeclared}",
                    file=sys.stderr,
                )
                return 1
        return 0

    try:
        # Unknown names raise ConfigError naming the unknown one and the valid list.
        for value in ("bogus", "power,bogus", "power,all,bogus"):
            _set_matrix_env(value, None)
            try:
                create_server()
            except ConfigError as exc:
                msg = str(exc)
                if "bogus" not in msg:
                    print(
                        f"error: {value!r}: error names no unknown toolset: {msg!r}",
                        file=sys.stderr,
                    )
                    return 1
                valid_list = "api, core, guests, infra, power, updates, all"
                if "Valid:" not in msg or valid_list not in msg:
                    print(
                        f"error: {value!r}: error lists wrong valid names: {msg!r}", file=sys.stderr
                    )
                    return 1
            else:
                print(
                    f"error: {value!r}: create_server() did not raise ConfigError", file=sys.stderr
                )
                return 1

        # "power": core tools + the power tools.
        _set_matrix_env("core", None)
        core_names, _, _ = await _matrix_counts(create_server())
        _set_matrix_env("power", None)
        power_names, power_resources, power_prompts = await _matrix_counts(create_server())
        if not {"guest_power_on", "guest_power_off"} <= power_names:
            print("error: power toolset missing guest_power_on/guest_power_off", file=sys.stderr)
            return 1
        if any(n.startswith("api_") for n in power_names):
            print("error: power toolset registered api tools", file=sys.stderr)
            return 1
        if "guest_create" in power_names:
            print("error: power toolset registered guest_create", file=sys.stderr)
            return 1
        if any(n.startswith("storage_") for n in power_names):
            print("error: power toolset registered storage tools", file=sys.stderr)
            return 1
        if power_names != core_names | {"guest_power_on", "guest_power_off"}:
            print(
                f"error: power toolset tools mismatch: {sorted(power_names)}",
                file=sys.stderr,
            )
            return 1
        if await _matrix_dual_registration("power", power_names, power_resources, power_prompts):
            return 1
        matrix_lines.append(_counts_line("power", power_names, power_resources, power_prompts))

        # " Power , API " behaves exactly like "power,api".
        _set_matrix_env(" Power , API ", None)
        spaced_server = create_server()
        spaced_names, spaced_resources, spaced_prompts = await _matrix_counts(spaced_server)
        _set_matrix_env("power,api", None)
        expected_names, _, _ = await _matrix_counts(create_server())
        if spaced_names != expected_names:
            print(
                f"error: ' Power , API ' tools differ from 'power,api': {sorted(spaced_names)}",
                file=sys.stderr,
            )
            return 1
        if await _matrix_dual_registration(
            "power,api", spaced_names, spaced_resources, spaced_prompts
        ):
            return 1
        matrix_lines.append(
            _counts_line("power,api", spaced_names, spaced_resources, spaced_prompts)
        )

        # "api,infra": api + infra tools, no guest power tool.
        _set_matrix_env("api,infra", None)
        infra_server = create_server()
        infra_names, infra_resources, infra_prompts = await _matrix_counts(infra_server)
        if "api_call" not in infra_names:
            print("error: api,infra toolset missing api_call", file=sys.stderr)
            return 1
        if "storage_create" not in infra_names:
            print("error: api,infra toolset missing storage_create", file=sys.stderr)
            return 1
        if "guest_power_off" in infra_names:
            print("error: api,infra toolset registered guest_power_off", file=sys.stderr)
            return 1
        if await _matrix_dual_registration(
            "api,infra", infra_names, infra_resources, infra_prompts
        ):
            return 1
        matrix_lines.append(_counts_line("api,infra", infra_names, infra_resources, infra_prompts))

        # "all" and "" give the same tool set as unset.
        unset_names = set(tools)
        for value in ("all", ""):
            _set_matrix_env(value, None)
            all_server = create_server()
            all_names, all_resources, all_prompts = await _matrix_counts(all_server)
            if all_names != unset_names:
                print(
                    f"error: toolset {value!r} tools differ from unset: {sorted(all_names)}",
                    file=sys.stderr,
                )
                return 1
            if await _matrix_dual_registration(
                f"toolset {value!r}", all_names, all_resources, all_prompts
            ):
                return 1
            matrix_lines.append(
                _counts_line(value or "<empty>", all_names, all_resources, all_prompts)
            )

        # Read-only mode: write tools hidden, reads kept, resources unchanged.
        _set_matrix_env(None, "true")
        read_only_server = create_server()
        ro_names, ro_resources, ro_prompts = await _matrix_counts(read_only_server)
        ro_tools = await read_only_server.list_tools()
        for tool in ro_tools:
            annotations = tool.annotations
            if annotations is None or annotations.read_only_hint is not True:
                print(
                    f"error: read-only server kept non-read-only tool {tool.name}", file=sys.stderr
                )
                return 1
        for name in ("guest_power_off", "guest_power_on", "api_call", "node_apt_update"):
            if name in ro_names:
                print(f"error: read-only server still registers {name}", file=sys.stderr)
                return 1
        for name in ("api_get", "get_nodes"):
            if name not in ro_names:
                print(f"error: read-only server lost {name}", file=sys.stderr)
                return 1
        if len(ro_resources) != len(resources):
            print(
                f"error: read-only server lost resources: {len(ro_resources)} != {len(resources)}",
                file=sys.stderr,
            )
            return 1
        if await _matrix_dual_registration("read-only", ro_names, ro_resources, ro_prompts):
            return 1
        matrix_lines.append(_counts_line("read-only", ro_names, ro_resources, ro_prompts))
    finally:
        if saved_toolsets is None:
            os.environ.pop("PROXMOX_MCP_TOOLSETS", None)
        else:
            os.environ["PROXMOX_MCP_TOOLSETS"] = saved_toolsets
        if saved_read_only is None:
            os.environ.pop("PROXMOX_MCP_READ_ONLY", None)
        else:
            os.environ["PROXMOX_MCP_READ_ONLY"] = saved_read_only

    print(
        f"ok: version {expected}, {len(tools)} tools, {len(resources)} resources, "
        "errors surface, confirm guard ok, "
        f"{len(sample_prompts)} workflow prompts ok"
    )
    print(f"ok: toolsets matrix: {'; '.join(matrix_lines)}")
    return 0


def _isolate_env() -> None:
    """Strip every PROXMOX_ env var, then point at a local unreachable host."""
    for key in list(os.environ):
        if key.startswith("PROXMOX_"):
            del os.environ[key]
    os.environ["PROXMOX_HOST"] = "127.0.0.1"
    os.environ["PROXMOX_PORT"] = "9"
    os.environ["PROXMOX_TOKEN_ID"] = "smoke@pve!smoke"  # noqa: S105 - fake smoke token
    os.environ["PROXMOX_TOKEN_SECRET"] = "not-a-secret"  # noqa: S105 - fake smoke token


async def main() -> int:
    _isolate_env()
    return await _run()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
