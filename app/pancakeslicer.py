"""Built-in, read-only PancakeSlicer server.

Only sends GET requests to PancakeSlicer's API (/api/v1). If PancakeSlicer uses tokens,
give it one with only the read scope, so PancakeSlicer itself refuses any change.
"""
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request

NAME = "claudehomelab-pancakeslicer"
INSTRUCTIONS = ("Read-only access to PancakeSlicer, a 3D printing slicer: saved printers and their live status, "
                "and slice jobs with their results. Start with list_printers or list_slices. Nothing here can "
                "slice, print or change anything.")


def schema(props=None, required=None):
    return {"type": "object", "properties": props or {}, "required": required or []}


ID = {"type": "string", "description": "Slice ID from list_slices"}
TOOLS = [
    {"name": "status", "description": "PancakeSlicer version and whether its slicing engine is healthy.", "inputSchema": schema()},
    {"name": "list_printers", "description": "Saved printer connections (Bambu, Klipper, OctoPrint, PrusaLink...). Start here.",
     "inputSchema": schema()},
    {"name": "printer_status", "description": "Live status of a saved printer: temperatures, AMS trays, print progress.",
     "inputSchema": schema({"printer": {"type": "string", "description": "Printer ID or name from list_printers"}}, ["printer"])},
    {"name": "list_slices", "description": "Recent slice jobs and their state.", "inputSchema": schema()},
    {"name": "get_slice", "description": "One slice job: settings, state, print time and filament use.",
     "inputSchema": schema({"id": ID}, ["id"])},
    {"name": "inspect_slice", "description": "Check a finished slice: temperatures, flow, layer times, overhangs, floating islands.",
     "inputSchema": schema({"id": ID}, ["id"])},
    {"name": "pancake_get", "description": "Any other GET in PancakeSlicer's API, like /processes or /filaments. See /api/v1/llms.txt.",
     "inputSchema": schema({"path": {"type": "string", "description": "Path after /api/v1, like /filaments"}}, ["path"])},
]
for t in TOOLS:
    t["annotations"] = {"readOnlyHint": True, "openWorldHint": False}


class Error(Exception):
    pass


def get(cfg, path):
    url = cfg["url"].rstrip("/") + "/api/v1" + path
    headers = {"Accept": "application/json"}
    if cfg.get("token"):
        headers["Authorization"] = "Bearer " + cfg["token"]
    req = urllib.request.Request(url, headers=headers)
    ctx = None
    if not cfg.get("verify_tls", True):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(req, timeout=60, context=ctx) as r:
            body = r.read(5_000_000)
            if "json" not in r.headers.get("Content-Type", ""):
                return body.decode("utf-8", "replace")[:20000]
            return json.loads(body or b"null")
    except urllib.error.HTTPError as e:
        detail = e.read(300).decode("utf-8", "replace")
        raise Error(f"PancakeSlicer answered {e.code}: {detail}")
    except (urllib.error.URLError, OSError) as e:
        raise Error(f"couldn't reach PancakeSlicer: {getattr(e, 'reason', e)}")
    except ValueError:
        raise Error("PancakeSlicer didn't answer with JSON")


def q(v):
    return urllib.parse.quote(str(v), safe="")


def printer_id(cfg, name):
    for c in (get(cfg, "/printer-connections") or {}).get("connections") or []:
        if name in (c.get("id"), c.get("printer")) or name.lower() == str(c.get("name", "")).lower():
            return c.get("printer") or c.get("id")
    return name


def call(cfg, name, a):
    if name == "status":
        return {"health": get(cfg, "/healthz"), "about": get(cfg, "/about")}
    if name == "list_printers":
        return get(cfg, "/printer-connections")
    if name == "printer_status":
        return get(cfg, f"/printers/{q(printer_id(cfg, str(a['printer'])))}/status")
    if name == "list_slices":
        return get(cfg, "/slices")
    if name == "get_slice":
        return get(cfg, f"/slices/{q(a['id'])}")
    if name == "inspect_slice":
        return get(cfg, f"/slices/{q(a['id'])}/inspect")
    if name == "pancake_get":
        path = "/" + str(a.get("path", "")).strip().removeprefix("/api/v1").lstrip("/")
        if ".." in path or "/tokens" in path or path.endswith(("/gcode", "/moves", "/render", "/events")):
            raise Error("that path isn't allowed here")
        return get(cfg, path)
    raise Error(f"unknown tool {name}")


def check(cfg):
    about = get(cfg, "/about") or {}
    n = len((get(cfg, "/printer-connections") or {}).get("connections") or [])
    v = about.get("version") if isinstance(about, dict) else None
    return f"PancakeSlicer {v or '?'} with {n} printers"
