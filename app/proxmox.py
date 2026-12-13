"""Built-in, read-only Proxmox MCP server.

Answers MCP requests itself (no extra process) and only ever sends GET requests to
the Proxmox API, with an API token. Give the token the PVEAuditor role so Proxmox
itself refuses any change, whatever happens here.
"""
import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request

PROTOCOL = "2025-06-18"
NODE = {"type": "string", "description": "Node name, as listed by list_nodes"}
VMID = {"type": "integer", "description": "VM or container ID"}
GUEST = {"type": "string", "enum": ["qemu", "lxc"], "description": "qemu for a VM, lxc for a container", "default": "qemu"}


def schema(props=None, required=None):
    return {"type": "object", "properties": props or {}, "required": required or []}


TOOLS = [
    {"name": "list_resources", "description": "Every VM, container, node and storage in the cluster with status, CPU, memory and disk. Start here.",
     "inputSchema": schema({"type": {"type": "string", "enum": ["vm", "node", "storage", "sdn"], "description": "Only this kind of resource"}})},
    {"name": "cluster_status", "description": "Cluster and quorum status, and which nodes are online.", "inputSchema": schema()},
    {"name": "list_nodes", "description": "Proxmox nodes with their CPU, memory and uptime.", "inputSchema": schema()},
    {"name": "node_status", "description": "Detailed status of one node: load, CPU, memory, swap, root disk, kernel and Proxmox version.",
     "inputSchema": schema({"node": NODE}, ["node"])},
    {"name": "guest_status", "description": "Current status of one VM or container: running or not, uptime, CPU, memory, disk and network use.",
     "inputSchema": schema({"node": NODE, "vmid": VMID, "type": GUEST}, ["node", "vmid"])},
    {"name": "guest_config", "description": "Configuration of one VM or container: cores, memory, disks, network, boot options.",
     "inputSchema": schema({"node": NODE, "vmid": VMID, "type": GUEST}, ["node", "vmid"])},
    {"name": "list_snapshots", "description": "Snapshots of one VM or container.",
     "inputSchema": schema({"node": NODE, "vmid": VMID, "type": GUEST}, ["node", "vmid"])},
    {"name": "list_storage", "description": "Storage on a node with used and free space.", "inputSchema": schema({"node": NODE}, ["node"])},
    {"name": "list_backups", "description": "Backup files on one storage of a node, newest first.",
     "inputSchema": schema({"node": NODE, "storage": {"type": "string"}, "vmid": {"type": "integer", "description": "Only this guest's backups"}}, ["node", "storage"])},
    {"name": "list_tasks", "description": "Recent tasks such as backups, migrations and updates, and whether they failed.",
     "inputSchema": schema({"node": {"type": "string", "description": "Only this node (default: whole cluster)"},
                            "errors": {"type": "boolean", "description": "Only failed tasks (needs node)"},
                            "limit": {"type": "integer", "default": 50}})},
    {"name": "task_log", "description": "Log of one task, by its UPID from list_tasks.",
     "inputSchema": schema({"node": NODE, "upid": {"type": "string"}, "limit": {"type": "integer", "default": 200}}, ["node", "upid"])},
    {"name": "api_get", "description": "Any other read from the Proxmox API (GET only), for example /nodes/pve/disks/list or /cluster/backup. Path is relative to /api2/json.",
     "inputSchema": schema({"path": {"type": "string"}}, ["path"])},
]
for t in TOOLS:
    t["annotations"] = {"readOnlyHint": True, "openWorldHint": False}


class Error(Exception):
    pass


def seg(v, what):
    """One safe path segment."""
    v = str(v)
    if not v or not re.match(r"^[A-Za-z0-9._:@!~-]+$", v):
        raise Error(f"bad {what}: {v!r}")
    return v


def get(cfg, path, params=None):
    base = cfg["url"].rstrip("/")
    if not base.endswith("/api2/json"):
        base += "/api2/json"
    if params:
        path += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    req = urllib.request.Request(base + path, method="GET", headers={
        "Authorization": f"PVEAPIToken={cfg['token_id']}={cfg['token_secret']}", "Accept": "application/json"})
    ctx = None
    if not cfg.get("verify_tls", True):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
            body = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raise Error(f"Proxmox answered {e.code}: {e.reason}")
    except (urllib.error.URLError, OSError) as e:
        raise Error(f"couldn't reach Proxmox: {getattr(e, 'reason', e)}")
    except ValueError:
        raise Error("Proxmox didn't answer with JSON")
    return body.get("data")


def call(cfg, name, a):
    g = lambda path, params=None: get(cfg, path, params)
    guest = lambda: f"/nodes/{seg(a.get('node'), 'node')}/{a.get('type') if a.get('type') in ('qemu', 'lxc') else 'qemu'}/{int(a['vmid'])}"
    if name == "list_resources":
        return g("/cluster/resources", {"type": a.get("type")})
    if name == "cluster_status":
        return g("/cluster/status")
    if name == "list_nodes":
        return g("/nodes")
    if name == "node_status":
        return g(f"/nodes/{seg(a.get('node'), 'node')}/status")
    if name == "guest_status":
        return g(guest() + "/status/current")
    if name == "guest_config":
        return g(guest() + "/config")
    if name == "list_snapshots":
        return g(guest() + "/snapshot")
    if name == "list_storage":
        return g(f"/nodes/{seg(a.get('node'), 'node')}/storage")
    if name == "list_backups":
        items = g(f"/nodes/{seg(a.get('node'), 'node')}/storage/{seg(a.get('storage'), 'storage')}/content",
                  {"content": "backup", "vmid": a.get("vmid")}) or []
        return sorted(items, key=lambda x: x.get("ctime", 0), reverse=True)
    if name == "list_tasks":
        limit = max(1, min(int(a.get("limit") or 50), 500))
        if a.get("node"):
            return g(f"/nodes/{seg(a['node'], 'node')}/tasks", {"limit": limit, "errors": 1 if a.get("errors") else None})
        return (g("/cluster/tasks") or [])[:limit]
    if name == "task_log":
        upid = urllib.parse.quote(str(a.get("upid", "")), safe="")
        return g(f"/nodes/{seg(a.get('node'), 'node')}/tasks/{upid}/log", {"limit": int(a.get("limit") or 200)})
    if name == "api_get":
        path = "/" + str(a.get("path", "")).strip().lstrip("/")
        if path.startswith("/api2/json/"):
            path = path[len("/api2/json"):]
        if ".." in path or not re.match(r"^/[A-Za-z0-9._:@!~=&?%/-]*$", path):
            raise Error("bad path")
        return g(path)
    raise Error(f"unknown tool {name}")


def handle(cfg, msg, version="dev"):
    """Answer one JSON-RPC message. Returns the response dict, or None for a notification."""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:
        return None
    ok = lambda result: {"jsonrpc": "2.0", "id": mid, "result": result}
    if method == "initialize":
        asked = params.get("protocolVersion")
        return ok({"protocolVersion": asked if asked in ("2025-06-18", "2025-03-26", "2024-11-05") else PROTOCOL,
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "claudehomelab-proxmox", "version": version},
                   "instructions": "Read-only access to a Proxmox VE cluster. Start with list_resources. Nothing here can change anything."})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        try:
            data = call(cfg, name, args)
            return ok({"content": [{"type": "text", "text": json.dumps(data, indent=1)}], "isError": False})
        except (Error, ValueError, KeyError, TypeError) as e:
            return ok({"content": [{"type": "text", "text": str(e)}], "isError": True})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def check(cfg):
    """Quick connection test for the page: Proxmox version, or raises Error."""
    v = get(cfg, "/version") or {}
    return f"Proxmox VE {v.get('version', '?')}"
