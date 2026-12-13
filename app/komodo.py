"""Built-in, read-only Komodo server.

Only calls Komodo's read API (POST /read/<Request>) with an API key. Use a Komodo
service user that only has Read (plus Logs) permissions, so Komodo itself refuses
any change.
"""
import json
import re
import ssl
import urllib.error
import urllib.request

NAME = "claudehomelab-komodo"
INSTRUCTIONS = ("Read-only access to Komodo: servers, stacks, deployments, containers and logs across every server "
                "Komodo manages. Start with list_stacks or list_servers. Nothing here can change anything.")


def schema(props=None, required=None):
    return {"type": "object", "properties": props or {}, "required": required or []}


TAIL = {"type": "integer", "description": "Number of log lines (max 5000)", "default": 100}
TOOLS = [
    {"name": "list_servers", "description": "Servers Komodo manages, with their state.", "inputSchema": schema()},
    {"name": "server_stats", "description": "CPU, memory and disk use of one server.",
     "inputSchema": schema({"server": {"type": "string", "description": "Server name or ID"}}, ["server"])},
    {"name": "list_stacks", "description": "Every stack with its server and state (running, stopped, unhealthy...). Start here.",
     "inputSchema": schema()},
    {"name": "stack_services", "description": "The services (containers) of one stack and their state.",
     "inputSchema": schema({"stack": {"type": "string"}}, ["stack"])},
    {"name": "stack_log", "description": "Recent log lines of a stack, optionally only some services.",
     "inputSchema": schema({"stack": {"type": "string"}, "services": {"type": "array", "items": {"type": "string"}}, "tail": TAIL}, ["stack"])},
    {"name": "list_deployments", "description": "Every single-container deployment with its server and state.", "inputSchema": schema()},
    {"name": "deployment_log", "description": "Recent log lines of a deployment.",
     "inputSchema": schema({"deployment": {"type": "string"}, "tail": TAIL}, ["deployment"])},
    {"name": "list_containers", "description": "Every container on every server (or one server), including ones Komodo doesn't manage.",
     "inputSchema": schema({"server": {"type": "string", "description": "Only this server"}})},
    {"name": "container_log", "description": "Recent log lines of any container on a server.",
     "inputSchema": schema({"server": {"type": "string"}, "container": {"type": "string"}, "tail": TAIL}, ["server", "container"])},
    {"name": "komodo_read", "description": "Any other Komodo read request, like GetStack or ListAlerts. See docs.rs/komodo_client, module api::read.",
     "inputSchema": schema({"request": {"type": "string", "description": "Request name, like ListAlerts"},
                            "params": {"type": "object", "default": {}}}, ["request"])},
]
for t in TOOLS:
    t["annotations"] = {"readOnlyHint": True, "openWorldHint": False}


class Error(Exception):
    pass


def read(cfg, request, params=None):
    if not re.match(r"^[A-Z][A-Za-z]+$", request or ""):
        raise Error(f"bad request name: {request!r}")
    url = cfg["url"].rstrip("/") + "/read/" + request
    req = urllib.request.Request(url, method="POST", data=json.dumps(params or {}).encode(), headers={
        "Content-Type": "application/json", "X-API-KEY": cfg["api_key"], "X-API-SECRET": cfg["api_secret"]})
    ctx = None
    if not cfg.get("verify_tls", True):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(req, timeout=60, context=ctx) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        detail = e.read(300).decode("utf-8", "replace")
        raise Error(f"Komodo answered {e.code}: {detail}")
    except (urllib.error.URLError, OSError) as e:
        raise Error(f"couldn't reach Komodo: {getattr(e, 'reason', e)}")
    except ValueError:
        raise Error("Komodo didn't answer with JSON")


def log_text(log):
    if not isinstance(log, dict):
        return log
    return ((log.get("stdout") or "") + (("\n" + log["stderr"]) if log.get("stderr") else "")).strip() or "(no log lines)"


def slim(items):
    """List items without the noise: name, id, tags and the info block."""
    out = []
    for i in items or []:
        row = {"name": i.get("name"), "id": i.get("id")}
        row.update(i.get("info") or {})
        out.append(row)
    return out


def tail(a):
    return max(1, min(int(a.get("tail") or 100), 5000))


def call(cfg, name, a):
    if name == "list_servers":
        return slim(read(cfg, "ListServers", {"limit": 0}))
    if name == "server_stats":
        return read(cfg, "GetSystemStats", {"server": str(a["server"])})
    if name == "list_stacks":
        return slim(read(cfg, "ListStacks", {"limit": 0}))
    if name == "stack_services":
        return read(cfg, "ListStackServices", {"stack": str(a["stack"])})
    if name == "stack_log":
        return log_text(read(cfg, "GetStackLog", {"stack": str(a["stack"]), "services": [str(s) for s in a.get("services") or []],
                                                  "tail": tail(a), "timestamps": True}))
    if name == "list_deployments":
        return slim(read(cfg, "ListDeployments", {"limit": 0}))
    if name == "deployment_log":
        return log_text(read(cfg, "GetDeploymentLog", {"deployment": str(a["deployment"]), "tail": tail(a), "timestamps": True}))
    if name == "list_containers":
        return read(cfg, "ListAllContainers", {"servers": [str(a["server"])] if a.get("server") else [], "limit": 0})
    if name == "container_log":
        return log_text(read(cfg, "GetContainerLog", {"server": str(a["server"]), "container": str(a["container"]),
                                                      "tail": tail(a), "timestamps": True}))
    if name == "komodo_read":
        params = a.get("params") or {}
        if not isinstance(params, dict):
            raise Error("params must be an object")
        return read(cfg, str(a.get("request", "")), params)
    raise Error(f"unknown tool {name}")


def check(cfg):
    v = read(cfg, "GetVersion") or {}
    n = len(read(cfg, "ListServers", {"limit": 0}) or [])
    return f"Komodo {v.get('version', '?')} with {n} servers"
