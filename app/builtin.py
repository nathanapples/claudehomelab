"""MCP over HTTP for the servers built into the app (proxmox.py, komodo.py, pancakeslicer.py).

Each module has NAME, INSTRUCTIONS, TOOLS, Error, call(cfg, tool, args) and check(cfg).
Answers are plain JSON, with no sessions and no streaming.
"""
import json

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")


def handle(mod, cfg, msg, version="dev"):
    """Answer one JSON-RPC message. Returns the response dict, or None for a notification."""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:
        return None
    ok = lambda result: {"jsonrpc": "2.0", "id": mid, "result": result}
    if method == "initialize":
        asked = params.get("protocolVersion")
        return ok({"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": mod.NAME, "version": version}, "instructions": mod.INSTRUCTIONS})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": mod.tools(cfg) if hasattr(mod, "tools") else mod.TOOLS})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        try:
            data = mod.call(cfg, name, args)
            text = data if isinstance(data, str) else json.dumps(data, indent=1)
            return ok({"content": [{"type": "text", "text": text}], "isError": False})
        except (mod.Error, ValueError, KeyError, TypeError) as e:
            return ok({"content": [{"type": "text", "text": str(e)}], "isError": True})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
