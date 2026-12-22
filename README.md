# Proxmox MCP Server

An STDIO-based [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server for the [Proxmox VE API](https://pve.proxmox.com/pve-docs/api-viewer/). Enables AI assistants like Claude to query and manage your Proxmox cluster through a standardized interface — curated tools for daily work plus a generic, schema-driven layer that reaches the rest of the API.

## Features

- **Node Management** — List nodes, view status, hardware, hosts, networks, storage, services, disks, certificates, and subscription
- **LXC Containers** — List, inspect, start/stop/shutdown/suspend/resume/reboot, and run package updates
- **QEMU VMs** — List, inspect, start/stop/shutdown/suspend/resume/reboot, and run package updates via guest agent
- **Guest Management** — Create, clone, configure, resize, move, snapshot, back up, restore, migrate, convert, and delete guests
- **Cluster Infrastructure** — Storage, node network, firewall, HA, ACL, services, and node power
- **Generic API Access** — Search, describe, and call any endpoint from the cluster's own API schema
- **Confirmation for every destructive action** — Native elicitation dialog where the client supports it, otherwise a one-time confirm token
- **Workflow prompts** — Seven built-in prompts for common operations (health check, safe guest update, snapshot before change, migrate, backup/restore test, capacity report, troubleshoot)
- **Read-only mode** — `PROXMOX_MCP_READ_ONLY=true` hides every write tool at startup (not just refuses it)
- **Task Tracking** — Monitor long-running operations (updates, reboots, etc.)
- **Human-Readable Output** — Byte values (memory, disk) are automatically converted to GB/MB/KB

## Prerequisites

- Python 3.10+
- A Proxmox VE cluster (7.x or later; the API schema is read from the cluster itself, so the generic layer matches its version)
- An API token or user credentials with appropriate permissions

### For VM Package Updates

The QEMU guest agent must be installed and running inside VMs that you want to manage with `vm_exec_update`:

1. Install inside the VM: `apt-get install qemu-guest-agent`
2. Enable in VM config (Proxmox UI: Options > QEMU Guest Agent > Enable)
3. Start the agent: `systemctl enable --now qemu-guest-agent`

### For LXC Package Updates

LXC containers support command execution natively through the Proxmox API. No additional agent is needed, but the container must be running.

## Installation

Requires [uv](https://docs.astral.sh/uv/) for dependency management.

```bash
# Clone the repository
git clone https://github.com/renewelches/proxmox-stdio-mcp.git
cd proxmox-stdio-mcp

# Install dependencies
uv sync

# Run the server
uv run proxmox-mcp
```

## Configuration

### Environment Variables

| Variable               | Required | Description                                                           |
| ---------------------- | -------- | --------------------------------------------------------------------- |
| `PROXMOX_HOST`         | Yes      | Proxmox host (e.g. `pve.example.com` or `https://192.168.1.100:8006`) |
| `PROXMOX_PORT`         | No       | API port (default: `8006`)                                            |
| `PROXMOX_USER`         | Auth     | Username (e.g. `root@pam`)                                            |
| `PROXMOX_PASSWORD`     | Auth     | Password                                                              |
| `PROXMOX_TOKEN_ID`     | Auth     | API token ID (e.g. `user@pam!my-token`)                               |
| `PROXMOX_TOKEN_SECRET` | Auth     | API token secret                                                      |
| `PROXMOX_VERIFY_SSL`   | No       | SSL verification: `true` or `false` (default: `true`). Prefer `REQUESTS_CA_BUNDLE` over `false` |
| `REQUESTS_CA_BUNDLE`   | No       | PEM file with the CA that signed the cluster's certificate (see below) |
| `PROXMOX_MCP_TOOLSETS` | No      | Comma-separated tool groups to register (default: unset = all groups; see Toolsets) |
| `PROXMOX_MCP_READ_ONLY` | No      | `true` hides every write tool (not just refuses it); resources stay (default: unset, writes allowed) |
| `PROXMOX_APIDOC_PATH`  | No       | Local `apidoc.js` or JSON schema, used instead of fetching from the cluster |

### Toolsets

The server registers the tools of a set of groups. `PROXMOX_MCP_TOOLSETS` is a
comma-separated, case-insensitive list of group names with optional whitespace;
unset, empty, or `all` registers every group. `core` is always on. An unknown
group name stops the server at startup with a clear error and exit code 2.

| Group | Tools (count) |
| ----- | ------------- |
| `core` (always on) | `get_all_guests`, `get_cluster_status`, `get_guest_config`, `get_guest_status`, `get_node_guests`, `get_node_hardware`, `get_node_hosts`, `get_node_networks`, `get_node_status`, `get_node_storage`, `get_nodes`, `get_task_log`, `get_task_status`, `list_node_tasks` (14) |
| `power` | `guest_power_off`, `guest_power_on` (2) |
| `guests` | `get_backup_jobs`, `get_guest_pending`, `get_guest_rrd`, `get_guest_snapshots`, `get_next_vmid`, `get_storage_content`, `guest_backup`, `guest_clone`, `guest_config_set`, `guest_convert_to_template`, `guest_create`, `guest_delete`, `guest_disk_move`, `guest_disk_resize`, `guest_migrate`, `guest_restore`, `guest_snapshot_create`, `guest_snapshot_delete`, `guest_snapshot_rollback` (19) |
| `infra` | `acl_update`, `firewall_rule_create`, `firewall_rule_delete`, `firewall_rule_update`, `get_acl`, `get_ceph_status`, `get_cluster_log`, `get_cluster_resources`, `get_firewall_aliases`, `get_firewall_ipsets`, `get_firewall_options`, `get_firewall_rules`, `get_groups`, `get_ha_resources`, `get_ha_status`, `get_node_certificates`, `get_node_disks`, `get_node_services`, `get_node_subscription`, `get_node_syslog`, `get_pools`, `get_roles`, `get_sdn_vnets`, `get_sdn_zones`, `get_users`, `ha_resource_add`, `ha_resource_remove`, `node_network_apply`, `node_network_create`, `node_network_delete`, `node_network_revert`, `node_network_update`, `node_power`, `node_service_action`, `storage_create`, `storage_delete`, `storage_update` (37) |
| `updates` | `lxc_exec_update`, `node_apt_list_upgrades`, `node_apt_update`, `refresh_apt_index_all_nodes`, `vm_exec_update` (5) |
| `api` | `api_call`, `api_describe`, `api_get`, `api_search` (4) |

`core` is always registered, so `PROXMOX_MCP_TOOLSETS=power` gives you `core` plus the `power` tools.

Claude Code defers tool definitions through tool search, so the default (all) is fine there. Clients without tool search — Claude Desktop, Cursor — should use a smaller set, e.g. `PROXMOX_MCP_TOOLSETS=core,power,api`, to keep the tool list manageable.

In read-only mode (`PROXMOX_MCP_READ_ONLY=true`) every tool whose annotations are not read-only is hidden at startup — not merely refused. Resources stay, since they are reads. The confirmation guard still refuses any mutating call that slips through.

### Generic API Schema

The generic API layer (`api_search`, `api_describe`, `api_get`, `api_call`) reads the cluster's own API schema. It is fetched once from `https://<host>:<port>/pve-docs/api-viewer/apidoc.js` and cached for 7 days under `$XDG_CACHE_HOME/proxmox-mcp/` (default `~/.cache/proxmox-mcp/`). The fetch is a plain unauthenticated GET — it never sends credentials. Set `PROXMOX_APIDOC_PATH` to a local `apidoc.js` or JSON schema to skip the fetch entirely, for example in offline environments.

### Self-Signed or Private-CA Certificates

Python does not use the macOS keychain or the system trust store; it trusts only the CA bundle that ships with `requests`. A cluster whose certificate is signed by a homelab CA, or the default self-signed Proxmox CA, fails with `SSLCertVerificationError` even if your browser trusts it.

Keep verification on and point `REQUESTS_CA_BUNDLE` at the CA certificate instead of setting `PROXMOX_VERIFY_SSL=false`:

```bash
# The Proxmox cluster CA is on every node at /etc/pve/pve-root-ca.pem
scp root@pve1:/etc/pve/pve-root-ca.pem ~/.config/proxmox-mcp/ca.pem
```

Then add `"REQUESTS_CA_BUNDLE": "/Users/you/.config/proxmox-mcp/ca.pem"` to the server's `env`. It applies to both the API client and the schema fetch. `PROXMOX_VERIFY_SSL=false` turns verification off completely; use it only for a throwaway test cluster.

### Authentication Priority

If both username/password and API token are configured, **username/password takes precedence**.

### Creating an API Token (Recommended)

```bash
# In the Proxmox UI: Datacenter > Permissions > API Tokens > Add
# Or via CLI on a Proxmox node:
pveum user token add root@pam mcp-token --privsep 0
```

> **Note:** Setting `--privsep 0` gives the token the same permissions as the user. For production use, create a dedicated user with minimal permissions (see below).

### MCP Client Configuration

#### Claude Desktop / Claude Code

Add to your MCP settings (`claude_desktop_config.json` or `.mcp.json`):

##### Option 1: Development (Using uv)

For active development or when running directly from the project directory:

```json
{
  "mcpServers": {
    "proxmox": {
      "command": "uv",
      "args": [
        "--directory",
        "/path/to/proxmox-stdio-mcp",
        "run",
        "proxmox-mcp"
      ],
      "env": {
        "PROXMOX_HOST": "https://pve.example.com:8006",
        "PROXMOX_TOKEN_ID": "user@pam!mcp-token",
        "PROXMOX_TOKEN_SECRET": "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx",
        "REQUESTS_CA_BUNDLE": "/path/to/pve-root-ca.pem"
      }
    }
  }
}
```

##### Option 2: Installed Package (Using Wheel)

For a distributed or installed version:

1. Build the wheel:

```bash
uv build
```

1. Install it:

```bash
uv tool install dist/proxmox_mcp-0.3.0-py3-none-any.whl
```

1. Update your MCP config:

```json
{
  "mcpServers": {
    "proxmox": {
      "command": "proxmox-mcp",
      "env": {
        "PROXMOX_HOST": "https://pve.example.com:8006",
        "PROXMOX_TOKEN_ID": "user@pam!mcp-token",
        "PROXMOX_TOKEN_SECRET": "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx",
        "REQUESTS_CA_BUNDLE": "/path/to/pve-root-ca.pem"
      }
    }
  }
}
```

Replace the placeholder values with your actual Proxmox configuration.

##### Option 3: Claude Code CLI (`claude mcp add`)

The Claude Code CLI can register the server directly from the wheel — no separate install step required:

```bash
claude mcp add proxmox \
  -e PROXMOX_HOST=https://pve.example.com:8006 \
  -e PROXMOX_TOKEN_ID=user@pam!mcp-token \
  -e PROXMOX_TOKEN_SECRET=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx \
  -e REQUESTS_CA_BUNDLE=/path/to/pve-root-ca.pem \
  -- uvx --from /path/to/dist/proxmox_mcp-0.3.0-py3-none-any.whl proxmox-mcp
```

`uvx --from` installs the wheel into an isolated environment on first run and caches it — no virtual environment management needed.

Alternatively, install the wheel as a persistent `uv` tool first:

```bash
uv tool install /path/to/dist/proxmox_mcp-0.3.0-py3-none-any.whl
```

Then register it with Claude Code:

```bash
claude mcp add proxmox \
  -e PROXMOX_HOST=https://pve.example.com:8006 \
  -e PROXMOX_TOKEN_ID=user@pam!mcp-token \
  -e PROXMOX_TOKEN_SECRET=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx \
  -e REQUESTS_CA_BUNDLE=/path/to/pve-root-ca.pem \
  -- proxmox-mcp
```

Verify the server is registered: `claude mcp list`

By default, `claude mcp add` registers the server at local scope: only you, only in the current project. Pass `--scope user` to make it available in all your projects, or `--scope project` to write it to `.mcp.json` in the current directory. Do not put a real token secret in a `.mcp.json` that is checked into version control.

### Verifying a Release

Instead of building the wheel yourself, you can download it from the [GitHub releases](https://github.com/renewelches/proxmox-stdio-mcp/releases). Each release ships the wheel, the sdist, a `checksums.txt`, and a keyless [cosign](https://docs.sigstore.dev/) signature bundle over the checksums. To verify a download:

```bash
cosign verify-blob checksums.txt \
  --bundle checksums.txt.sigstore.json \
  --certificate-identity-regexp '^https://github.com/renewelches/proxmox-stdio-mcp/' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
sha256sum --ignore-missing --check checksums.txt
```

Releases also carry a GitHub build provenance attestation:

```bash
gh attestation verify proxmox_mcp-*.whl --repo renewelches/proxmox-stdio-mcp
```

## Confirmation of destructive actions

Every destructive tool — and every `api_call` — runs behind a confirmation guard before anything changes:

- **Clients that support MCP elicitation** show a native yes/no dialog for the action and its preview, and the action runs only if the user accepts.
- **Other clients** get a `CONFIRMATION REQUIRED` preview and a one-time `confirm_token`. The token is bound to the exact tool and its arguments, is valid for 120 seconds and works once. The assistant must show the preview and pass the token only after the user explicitly agrees — never on the user's behalf.
- Which tools are destructive is marked with `destructiveHint` in the tool annotations.

The token flow relies on the assistant asking the user, so it is not a hard guarantee: an assistant that ignores the preview would still act. Elicitation — or the client's own per-tool approval prompts — gives the stronger guarantee. Keep Claude Code's tool permission prompts on for destructive tools.

## Generic API access

The curated tools cover daily work; everything else goes through the schema-driven generic layer, built from the cluster's own API schema. The workflow is:

```text
api_search "snapshot"  →  api_describe "/nodes/{node}/qemu/{vmid}/snapshot"  →  api_get / api_call
```

- `api_search` finds endpoints by path/description keywords.
- `api_describe` shows the description, permission, parameters and return type for one endpoint.
- `api_get` reads a GET endpoint (also registered as the `proxmox://api/{+path}` resource).
- `api_call` performs a POST/PUT/DELETE — **every `api_call` is confirmed**, like any other destructive tool.

Curated tools are preferred when they exist; the generic layer is for the long tail.

Some endpoints are refused even with confirmation, because they return secrets or run arbitrary commands:

- Ticket and proxy endpoints (`/access/ticket`, `/vncproxy`, `/termproxy`, `/spiceproxy`, `/vncwebsocket`, `/mtunnel`, `/mtunnelwebsocket`)
- Agent exec and file access (`/agent/exec`, `/agent/exec-status`, `/agent/file-write`, `/agent/file-read`)
- Node execute (`/nodes/{node}/execute`)
- Password and TFA (`/access/password`, `/access/tfa`)
- Token creation (`POST`/`PUT` on `/access/users/{userid}/token/{tokenid}` — it returns the secret)

Secrets are redacted in all responses (tokens, CSRF tokens, passwords, private keys, and similar).

## Required Permissions

### Minimal Read-Only (Resources Only)

For listing and inspecting nodes, VMs, and containers:

| Permission        | Path               | Used By                                                                              |
| ----------------- | ------------------ | ------------------------------------------------------------------------------------ |
| `Sys.Audit`       | `/`                | `proxmox://nodes`, `proxmox://cluster/status`                                        |
| `VM.Audit`        | `/`                | `proxmox://guests/{kind}`                                                            |
| `Sys.Audit`       | `/nodes/{node}`    | `proxmox://nodes/{node}/status`, `.../hosts`, `.../hardware`, `.../network`          |
| `Datastore.Audit` | `/storage/{storage}` | `proxmox://nodes/{node}/storage`                                                   |
| `VM.Audit`        | `/vms/{vmid}`      | `proxmox://nodes/{node}/guests/{kind}`, `.../{kind}/{vmid}/status`, `.../{kind}/{vmid}/config` |

### Lifecycle Management (Start/Stop/Reboot)

| Permission     | Path          | Used By                                                                                                                                                          |
| -------------- | ------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `VM.PowerMgmt` | `/vms/{vmid}` | `guest_power_on`, `guest_power_off` |

### Guest Management

| Permission             | Path                | Used By                                                                                                                              |
| ---------------------- | ------------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| `VM.Allocate`          | `/vms/{vmid}`       | `guest_create`, `guest_convert_to_template`, `guest_delete`                                                                           |
| `VM.Clone`             | `/vms/{vmid}`       | `guest_clone` (plus `VM.Allocate` on `/vms/{newid}`)                                                                                  |
| `VM.Config.*`          | `/vms/{vmid}`       | `guest_config_set` (any of Disk, CPU, Memory, Network, Options)                                                                       |
| `VM.Config.Disk`       | `/vms/{vmid}`       | `guest_disk_resize`, `guest_disk_move`                                                                                                |
| `VM.Snapshot`          | `/vms/{vmid}`       | `guest_snapshot_create`, `guest_snapshot_delete`                                                                                      |
| `VM.Snapshot.Rollback` | `/vms/{vmid}`       | `guest_snapshot_rollback`                                                                                                            |
| `VM.Backup`            | `/vms/{vmid}`       | `guest_backup`, `guest_restore` (plus `Datastore.AllocateSpace` on `/storage/{storage}` for backups)                                 |
| `VM.Migrate`           | `/vms/{vmid}`       | `guest_migrate`                                                                                                                      |

### Cluster Infrastructure

| Permission            | Path                | Used By                                                                                                     |
| --------------------- | ------------------- | ------------------------------------------------------------------------------------------------------------ |
| `Datastore.Allocate`  | `/storage`          | `storage_create`, `storage_delete`                                                                           |
| `Datastore.Allocate`  | `/storage/{storage}`| `storage_update`                                                                                            |
| `Sys.Modify`          | `/nodes/{node}`     | `node_network_create`, `node_network_update`, `node_network_delete`, `node_network_apply`, `node_network_revert`, `node_service_action` |
| `Sys.Modify`          | `/` (cluster)       | `firewall_rule_create`, `firewall_rule_update`, `firewall_rule_delete` (guest scope: `VM.Config.Network` on `/vms/{vmid}`) |
| `Sys.Console`         | `/`                 | `ha_resource_add`, `ha_resource_remove`                                                                      |
| `Permissions.Modify`  | `/access`           | `acl_update`                                                                                                 |
| `Sys.PowerMgmt`       | `/nodes/{node}`     | `node_power`                                                                                                 |
| `SDN.Audit`           | `/sdn/zones/{zone}` | `get_sdn_zones`, `get_sdn_vnets`                                                                             |
| `Pool.Audit`          | `/pool/{poolid}`    | `get_pools`                                                                                                  |
| `Sys.Syslog`          | `/` and `/nodes/{node}` | `get_cluster_log`, `get_node_syslog`                                                                     |

### Generic Access

| Permission | Path | Used By |
| ---------- | ---- | ------- |
| per endpoint | per endpoint | `api_search`, `api_describe`, `api_get`, `api_call` — `api_describe` shows the exact permission string for each endpoint |

### Package Updates

| Permission   | Path            | Used By                               |
| ------------ | --------------- | ------------------------------------- |
| `Sys.Modify` | `/nodes/{node}` | `node_apt_update`, `refresh_apt_index_all_nodes` |
| `Sys.Audit`  | `/nodes/{node}` | `node_apt_list_upgrades`              |
| `VM.Console` | `/vms/{vmid}`   | `lxc_exec_update`                     |
| `VM.Monitor` | `/vms/{vmid}`   | `vm_exec_update`                      |

### Task Tracking

| Permission  | Path            | Used By                                              |
| ----------- | --------------- | ---------------------------------------------------- |
| `Sys.Audit` | `/nodes/{node}` | `get_task_status`, `get_task_log`, `list_node_tasks` |

### Example: Creating a Minimal-Permission User

```bash
# Create a dedicated user
pveum user add mcp@pve

# Create a role with read-only permissions
pveum role add MCPReadOnly -privs "Sys.Audit,VM.Audit"

# Create a role with full MCP permissions
pveum role add MCPFull -privs "Sys.Audit,Sys.Syslog,Sys.Modify,Sys.PowerMgmt,Sys.Console,VM.Audit,VM.Allocate,VM.Clone,VM.Config.CDROM,VM.Config.CPU,VM.Config.Cloudinit,VM.Config.Disk,VM.Config.HWType,VM.Config.Memory,VM.Config.Network,VM.Config.Options,VM.Snapshot,VM.Snapshot.Rollback,VM.Backup,VM.Migrate,VM.Console,VM.Monitor,Datastore.Audit,Datastore.Allocate,Datastore.AllocateSpace,SDN.Audit,Pool.Audit,Permissions.Modify"
# pveum does not accept wildcards such as VM.Config.*; list each privilege.
# On PVE 9, VM.Monitor is replaced by the VM.GuestAgent.* privileges (needed by vm_exec_update).

# Assign the role (use MCPReadOnly or MCPFull)
pveum aclmod / -user mcp@pve -role MCPFull

# Create an API token
pveum user token add mcp@pve mcp-token --privsep 0
```

## Available Resources & Tools

### Reads (Resource URI + Tool Name)

All read-only GET operations are exposed as [MCP resources](https://spec.modelcontextprotocol.io/specification/2025-03-26/server/resources/) with URI templates. This gives clients semantic clarity (safe reads vs. effectful actions), caching, and discoverability.

Each one is **also registered as a tool** under its function name. Claude Desktop and Claude Code do not read resources on their own — resources have to be attached manually by the user, so a model-initiated read is impossible through the resource interface alone. The duplicate tool registration is what makes these reads usable in practice; the resource remains the canonical definition, and clients that do support resources will see both.

| URI | Tool name |
| --- | --------- |
| `proxmox://nodes` | `get_nodes` |
| `proxmox://nodes/{node}/status` | `get_node_status` |
| `proxmox://nodes/{node}/hosts` | `get_node_hosts` |
| `proxmox://nodes/{node}/hardware` | `get_node_hardware` |
| `proxmox://nodes/{node}/network` | `get_node_networks` |
| `proxmox://nodes/{node}/storage` | `get_node_storage` |
| `proxmox://nodes/{node}/services` | `get_node_services` |
| `proxmox://nodes/{node}/syslog` | `get_node_syslog` |
| `proxmox://nodes/{node}/disks` | `get_node_disks` |
| `proxmox://nodes/{node}/certificates` | `get_node_certificates` |
| `proxmox://nodes/{node}/subscription` | `get_node_subscription` |
| `proxmox://cluster/status` | `get_cluster_status` |
| `proxmox://cluster/nextid` | `get_next_vmid` |
| `proxmox://cluster/backup` | `get_backup_jobs` |
| `proxmox://cluster/resources` | `get_cluster_resources` |
| `proxmox://cluster/log` | `get_cluster_log` |
| `proxmox://cluster/ha/status` | `get_ha_status` |
| `proxmox://cluster/ha/resources` | `get_ha_resources` |
| `proxmox://cluster/firewall/aliases` | `get_firewall_aliases` |
| `proxmox://cluster/firewall/ipsets` | `get_firewall_ipsets` |
| `proxmox://cluster/sdn/zones` | `get_sdn_zones` |
| `proxmox://cluster/sdn/vnets` | `get_sdn_vnets` |
| `proxmox://cluster/ceph/status` | `get_ceph_status` |
| `proxmox://pools` | `get_pools` |
| `proxmox://access/users` | `get_users` |
| `proxmox://access/groups` | `get_groups` |
| `proxmox://access/roles` | `get_roles` |
| `proxmox://access/acl` | `get_acl` |
| `proxmox://nodes/{node}/guests/{kind}` | `get_node_guests` |
| `proxmox://guests/{kind}` | `get_all_guests` |
| `proxmox://nodes/{node}/{kind}/{vmid}/status` | `get_guest_status` |
| `proxmox://nodes/{node}/{kind}/{vmid}/config` | `get_guest_config` |
| `proxmox://nodes/{node}/{kind}/{vmid}/snapshots` | `get_guest_snapshots` |
| `proxmox://nodes/{node}/{kind}/{vmid}/pending` | `get_guest_pending` |
| `proxmox://nodes/{node}/{kind}/{vmid}/rrd/{timeframe}` | `get_guest_rrd` |
| `proxmox://nodes/{node}/storage/{storage}/content` | `get_storage_content` |
| `proxmox://firewall/{scope}/{target}/rules` | `get_firewall_rules` |
| `proxmox://firewall/{scope}/{target}/options` | `get_firewall_options` |
| `proxmox://api/{+path}` | `api_get` |

### Guest Lifecycle

| Tool | Description |
| ---- | ----------- |
| `guest_power_on` | Power on a stopped guest (action: start) or resume a suspended one (action: resume) |
| `guest_power_off` (confirm) | Hard-stop (action: stop), gracefully shut down (action: shutdown), suspend (action: suspend) or reboot (action: reboot) a guest |

### Guest Management

| Tool | Description |
| ---- | ----------- |
| `guest_create` | Create a QEMU VM or LXC container |
| `guest_clone` | Clone a QEMU VM or LXC container |
| `guest_config_set` (confirm) | Set configuration options (destructive changes require confirmation) |
| `guest_disk_resize` (confirm) | Resize a guest disk/volume |
| `guest_disk_move` (confirm) | Move a guest disk/volume to another storage |
| `guest_snapshot_create` | Create a snapshot |
| `guest_snapshot_rollback` (confirm) | Roll back to a snapshot (all changes since are lost) |
| `guest_snapshot_delete` (confirm) | Delete a snapshot |
| `guest_backup` (confirm) | Back up with vzdump (suspend/stop modes interrupt the guest) |
| `guest_restore` (confirm) | Restore from a backup archive |
| `guest_migrate` (confirm) | Migrate to another node |
| `guest_convert_to_template` (confirm) | Convert to a template (irreversible) |
| `guest_delete` (confirm) | Delete a guest and its disks |

### Cluster Infrastructure

| Tool | Description |
| ---- | ----------- |
| `storage_create` (confirm) | Create a storage entry |
| `storage_update` (confirm) | Update a storage entry |
| `storage_delete` (confirm) | Delete a storage entry (data on the target is not deleted) |
| `node_network_create` (confirm) | Create a node network interface (staged) |
| `node_network_update` (confirm) | Update a node network interface (staged) |
| `node_network_delete` (confirm) | Delete a node network interface (staged) |
| `node_network_apply` (confirm) | Apply staged network changes |
| `node_network_revert` (confirm) | Revert staged network changes |
| `firewall_rule_create` (confirm) | Create a firewall rule |
| `firewall_rule_update` (confirm) | Update a firewall rule |
| `firewall_rule_delete` (confirm) | Delete a firewall rule |
| `ha_resource_add` (confirm) | Add a resource to the HA stack |
| `ha_resource_remove` (confirm) | Remove a resource from the HA stack |
| `acl_update` (confirm) | Update the ACL at a path |
| `node_service_action` (confirm) | Start/stop/restart/reload a node service |
| `node_power` (confirm) | Reboot or shut down a node |

### Package Updates

| Tool | Description |
| ---- | ----------- |
| `node_apt_update` | Run `apt-get update` on a node |
| `node_apt_list_upgrades` | List available package upgrades on a node |
| `refresh_apt_index_all_nodes` | Run `apt-get update` on all nodes (refreshes apt index only — does not upgrade) |
| `lxc_exec_update` (confirm) | Run apt commands inside an LXC container |
| `vm_exec_update` (confirm) | Run apt commands inside a VM (requires guest agent) |

### Tasks

| Tool | Description |
| ---- | ----------- |
| `get_task_status` | Check status of a running task by UPID |
| `get_task_log` | Get log output of a task |
| `list_node_tasks` | List recent tasks on a node |

### Generic API

| Tool | Description |
| ---- | ----------- |
| `api_search` | Search the API schema for endpoints |
| `api_describe` | Show one endpoint's description, permission, parameters, returns |
| `api_get` | Read a GET endpoint (redacted) |
| `api_call` (confirm) | Call a POST/PUT/DELETE endpoint (redacted, always confirmed) |

## Workflow prompts

Seven prompts are registered for common operations:

| Prompt | Arguments | What it does |
| ------ | --------- | ------------ |
| `cluster_health_check` | — | Read-only health check of the whole cluster (quorum, nodes, HA, Ceph, storage, log, subscriptions) |
| `safe_guest_update` | `node`, `vmid`, `kind` (default `qemu`) | Snapshot a guest, update its packages, verify, and offer rollback |
| `snapshot_before_change` | `node`, `vmid`, `kind` (default `qemu`), `change` (default empty) | Create a snapshot, confirm it exists, then do the change |
| `migrate_guest` | `node`, `vmid`, `target`, `kind` (default `qemu`) | Pre-check a migration target, migrate, track and verify |
| `backup_and_restore_test` | `node`, `vmid`, `kind` (default `qemu`), `storage` (default `local`) | Back up in snapshot mode and restore to a fresh VMID as a test |
| `capacity_report` | — | Read-only per-node capacity and overcommit report |
| `troubleshoot_guest` | `node`, `vmid`, `kind` (default `qemu`) | Read-only diagnosis of a guest (status, config, RRD, tasks, syslog, firewall) |

## Upgrading from 0.3.x

0.4.0 merges the QEMU/LXC near-duplicate tools into kind-taking tools. Tool
names changed — update prompts, scripts and MCP configs that name them.

| 0.3.x tool | 0.4.0 replacement |
| --- | --- |
| `lxc_start` | `guest_power_on` (action: start, kind: lxc) |
| `lxc_resume` | `guest_power_on` (action: resume, kind: lxc) |
| `vm_start` | `guest_power_on` (action: start, kind: qemu) |
| `vm_resume` | `guest_power_on` (action: resume, kind: qemu) |
| `lxc_stop` | `guest_power_off` (action: stop, kind: lxc) |
| `vm_stop` | `guest_power_off` (action: stop, kind: qemu) |
| `lxc_shutdown` | `guest_power_off` (action: shutdown, kind: lxc) |
| `vm_shutdown` | `guest_power_off` (action: shutdown, kind: qemu) |
| `lxc_suspend` | `guest_power_off` (action: suspend, kind: lxc) |
| `vm_suspend` | `guest_power_off` (action: suspend, kind: qemu) |
| `lxc_reboot` | `guest_power_off` (action: reboot, kind: lxc) |
| `vm_reboot` | `guest_power_off` (action: reboot, kind: qemu) |
| `get_lxc_status` | `get_guest_status` (kind: lxc) — resource `proxmox://nodes/{node}/{kind}/{vmid}/status` |
| `get_vm_status` | `get_guest_status` (kind: qemu) — resource `proxmox://nodes/{node}/{kind}/{vmid}/status` |
| `get_lxc_config` | `get_guest_config` (kind: lxc) — resource `proxmox://nodes/{node}/{kind}/{vmid}/config` |
| `get_vm_config` | `get_guest_config` (kind: qemu) — resource `proxmox://nodes/{node}/{kind}/{vmid}/config` |
| `get_node_lxcs` | `get_node_guests` (kind: lxc) — resource `proxmox://nodes/{node}/guests/{kind}` |
| `get_node_vms` | `get_node_guests` (kind: qemu) — resource `proxmox://nodes/{node}/guests/{kind}` |
| `get_all_lxcs` | `get_all_guests` (kind: lxc) — resource `proxmox://guests/{kind}` |
| `get_all_vms` | `get_all_guests` (kind: qemu) — resource `proxmox://guests/{kind}` |

## Security Notes

- **Confirmation guard**: Destructive tools (and every `api_call`) run behind a confirmation guard — native elicitation where the client supports it, otherwise a one-time `confirm_token` bound to the exact tool and arguments.
- **Read-only mode**: Set `PROXMOX_MCP_READ_ONLY=true` to hide every write tool at startup (not just refuse it). Resources stay, since they are reads; the confirmation guard still refuses any mutating call that slips through.
- **Denylist**: Ticket/proxy endpoints, agent exec and file access, `/nodes/{node}/execute`, password and TFA, and token creation are refused even with confirmation.
- **Redaction**: Secrets (tickets, CSRF tokens, passwords, private keys, token values) are redacted in all responses, including the access/user/group/role/ACL reads.
- **Command Whitelist**: The `lxc_exec_update` and `vm_exec_update` tools only allow these commands:
  - `apt-get update`
  - `apt-get upgrade -y`
  - `apt-get dist-upgrade -y`

  All other commands are rejected.

- **Schema fetch never sends credentials**: The generic API schema is fetched from the cluster over an unauthenticated GET; `PROXMOX_APIDOC_PATH` lets you use a local file instead.
- **SSL Verification**: Enabled by default (`PROXMOX_VERIFY_SSL=true`). For a self-signed or private CA, set `REQUESTS_CA_BUNDLE` to the CA certificate rather than turning verification off.

## Error Handling

All resources and tools include permission-aware error handling. When the API token lacks a required privilege, the error message tells you exactly which Proxmox permission is missing:

```
Permission denied: ["perm", "/vms/{vmid}", ["VM.PowerMgmt"]] — ensure the API token/user has this privilege. Proxmox response: ...
```

Other error types (401 auth failure, 404 not found, 500 server error) also return clear, actionable messages.

## Extending

The server is designed to be extended with additional Proxmox API endpoints. The rules are in [AGENTS.md](AGENTS.md) — read it first:

1. Read-only GET operations go in `proxmox_mcp/resources/` with `@mcp.tool(title=..., annotations=READ)` stacked above `@mcp.resource()` (dual registration is deliberate — Claude Desktop and Claude Code do not read resources on their own).
2. Mutating operations go in `proxmox_mcp/tools/` with `@mcp.tool(title=..., annotations=...)` only.
3. Every function is decorated with `@handle_proxmox_error('["perm", "/path", ["Required.Privilege"]]')`.
4. Destructive tools use `destructive(...)` annotations and call the confirm guard (`require_confirmation`) before changing anything — see `proxmox_mcp/confirm.py`.
5. Import and register the module in `proxmox_mcp/server.py`, and run `make check`.

## License

[Apache License 2.0](LICENSE) — Copyright (c) 2026 René Welches
