// Hand-written minimal apidoc.js fixture (NOT copied from a real cluster).
const apiSchema = [
  {
    "children": [
      {
        "info": {
          "GET": {
            "allowtoken": 1,
            "description": "List nodes.",
            "method": "GET",
            "name": "nodes_index",
            "parameters": { "additionalProperties": 0, "properties": {} },
            "permissions": { "check": ["perm", "/", ["Sys.Audit"]] },
            "returns": { "type": "array" }
          }
        },
        "leaf": 1,
        "path": "/nodes",
        "text": "nodes"
      },
      {
        "info": {
          "GET": {
            "allowtoken": 1,
            "description": "Get node status.",
            "method": "GET",
            "name": "get_node_status",
            "parameters": {
              "additionalProperties": 0,
              "properties": {
                "node": {
                  "description": "Node name.",
                  "type": "string",
                  "typetext": "<string>"
                }
              }
            },
            "permissions": { "check": ["perm", "/nodes/{node}", ["Sys.Audit"]] },
            "returns": { "type": "object" }
          },
          "POST": {
            "allowtoken": 1,
            "description": "Trigger a node command.",
            "method": "POST",
            "name": "node_command",
            "parameters": {
              "additionalProperties": 0,
              "properties": {
                "command": {
                  "description": "Command to run.",
                  "enum": ["reboot", "shutdown"],
                  "optional": 0,
                  "type": "string",
                  "typetext": "<string>"
                },
                "node": {
                  "description": "Node name.",
                  "type": "string",
                  "typetext": "<string>"
                }
              }
            },
            "permissions": { "check": ["perm", "/nodes/{node}", ["Sys.Modify"]] },
            "returns": { "type": "string" }
          }
        },
        "leaf": 1,
        "path": "/nodes/{node}/status",
        "text": "status"
      },
      {
        "info": {
          "GET": {
            "allowtoken": 1,
            "description": "Get VM configuration.",
            "method": "GET",
            "name": "get_vm",
            "parameters": {
              "additionalProperties": 0,
              "properties": {
                "node": {
                  "description": "Node name.",
                  "type": "string",
                  "typetext": "<string>"
                },
                "vmid": {
                  "description": "VM ID.",
                  "type": "integer",
                  "typetext": "<integer>"
                }
              }
            },
            "permissions": { "check": ["perm", "/vms/{vmid}", ["VM.Audit"]] },
            "returns": { "type": "object" }
          },
          "DELETE": {
            "allowtoken": 1,
            "description": "Delete a VM.",
            "method": "DELETE",
            "name": "delete_vm",
            "parameters": {
              "additionalProperties": 0,
              "properties": {
                "purge": {
                  "default": 0,
                  "description": "Remove config and disks.",
                  "optional": 1,
                  "type": "boolean",
                  "typetext": "<boolean>"
                },
                "node": {
                  "description": "Node name.",
                  "type": "string",
                  "typetext": "<string>"
                },
                "vmid": {
                  "description": "VM ID.",
                  "type": "integer",
                  "typetext": "<integer>"
                }
              }
            },
            "permissions": { "check": ["perm", "/vms/{vmid}", ["VM.PowerMgmt"]] },
            "returns": { "type": "null" }
          }
        },
        "leaf": 1,
        "path": "/nodes/{node}/qemu/{vmid}",
        "text": "qemu/{vmid}"
      },
      {
        "info": {
          "POST": {
            "allowtoken": 1,
            "description": "Execute a command via the guest agent.",
            "method": "POST",
            "name": "agent_exec",
            "parameters": {
              "additionalProperties": 0,
              "properties": {
                "command": {
                  "description": "Command to run.",
                  "type": "string",
                  "typetext": "<string>"
                }
              }
            },
            "permissions": { "check": ["perm", "/vms/{vmid}", ["VM.Monitor"]] },
            "returns": { "type": "object" }
          }
        },
        "leaf": 1,
        "path": "/nodes/{node}/qemu/{vmid}/agent/exec",
        "text": "agent/exec"
      },
      {
        "info": {
          "POST": {
            "allowtoken": 1,
            "description": "Create a new ticket.",
            "method": "POST",
            "name": "create_ticket",
            "parameters": {
              "additionalProperties": 0,
              "properties": {
                "username": {
                  "description": "Username.",
                  "type": "string",
                  "typetext": "<string>"
                }
              }
            },
            "permissions": { "check": ["perm", "/access/ticket", ["User.Audit"]] },
            "returns": { "type": "object" }
          }
        },
        "leaf": 1,
        "path": "/access/ticket",
        "text": "ticket"
      },
      {
        "info": {
          "GET": {
            "allowtoken": 1,
            "description": "Get the next free VM ID.",
            "method": "GET",
            "name": "cluster_nextid",
            "parameters": {
              "additionalProperties": 0,
              "properties": {
                "vmid": {
                  "description": "Starting VM ID.",
                  "optional": 1,
                  "type": "integer",
                  "typetext": "<integer>"
                }
              }
            },
            "permissions": { "check": ["perm", "/cluster/nextid", ["Sys.Audit"]] },
            "returns": { "type": "integer" }
          }
        },
        "leaf": 1,
        "path": "/cluster/nextid",
        "text": "nextid"
      }
    ],
    "leaf": 0,
    "path": "",
    "text": ""
  }
];
// Trailing JS (ExtJS-style) that is not part of the schema; must be ignored.
var apiSchemaMeta = { generated: "2026-12-20", cluster: "fixture" };
console.log("loaded apiSchema");
