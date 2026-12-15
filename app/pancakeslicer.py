"""Built-in PancakeSlicer server.

Read-only (GET requests to /api/v1) unless the connection allows more: "allow slicing" adds
slicing a model, "allow printing" adds sending a finished slice to a printer and pausing,
resuming or stopping a print. With tokens, give it the matching scopes (read, slice, print).
"""
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request

NAME = "claudehomelab-pancakeslicer"
INSTRUCTIONS = ("Read-only access to PancakeSlicer, a 3D printing slicer: saved printers and their live status, "
                "and slice jobs with their results. Start with list_printers or list_slices. If printing is allowed, "
                "send_to_printer and printer_control are there too. If slicing is allowed, slice_model is there too. "
                "Always ask the user before using them.")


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
PRINTER = {"type": "string", "description": "Printer ID or name from list_printers"}
PRINT_TOOLS = [
    {"name": "send_to_printer", "description": "Send a finished slice to a printer and start it. Ask the user first.",
     "inputSchema": schema({"id": ID, "printer": PRINTER, "start": {"type": "boolean", "default": True}}, ["id", "printer"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}},
    {"name": "printer_control", "description": "Pause, resume or stop the print on a printer. Ask the user first.",
     "inputSchema": schema({"printer": PRINTER, "action": {"type": "string", "enum": ["pause", "resume", "stop"]}}, ["printer", "action"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": False}},
]

SLICE_TOOLS = [
    {"name": "slice_model", "description": "Start a new slice of a model and wait up to a minute for it. Give a project "
     "(from /projects) or a url to a model file. Printer and process default to the project's. Ask the user first.",
     "inputSchema": schema({
         "project": {"type": "string", "description": "Project ID or name from pancake_get /projects"},
         "url": {"type": "string", "description": "Direct link to a model file (STL, 3MF, STEP, OBJ)"},
         "printer": {"type": "string", "description": "Printer profile ID or name from pancake_get /printers"},
         "process": {"type": "string", "description": "Process profile ID or name from pancake_get /processes"},
         "filaments": {"type": "array", "items": {"type": "string"}, "description": "Filament profiles, one per slot (optional)"},
         "settings": {"type": "object", "description": "Setting overrides, like {\"sparse_infill_density\": \"20%\"}"}}),
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}},
]


def tools(cfg):
    return TOOLS + (SLICE_TOOLS if cfg.get("allow_slice") else []) + (PRINT_TOOLS if cfg.get("allow_print") else [])


class Error(Exception):
    pass


def get(cfg, path, body=None, extra=None):
    url = cfg["url"].rstrip("/") + "/api/v1" + path
    headers = {"Accept": "application/json", **(extra or {})}
    if cfg.get("token"):
        headers["Authorization"] = "Bearer " + cfg["token"]
    data = None
    if body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET", headers=headers)
    ctx = None
    if not cfg.get("verify_tls", True):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(req, timeout=90, context=ctx) as r:
            out = r.read(5_000_000)
            if not out:
                return {"ok": True}
            if "json" not in r.headers.get("Content-Type", ""):
                return out.decode("utf-8", "replace")[:20000]
            return json.loads(out)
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


def slice_model(cfg, a):
    spec = {k: a[k] for k in ("printer", "process", "filaments", "settings") if a.get(k)}
    if a.get("project"):
        name = str(a["project"])
        pid = next((p.get("id") for p in get(cfg, "/projects") or []
                    if name in (p.get("id"),) or name.lower() == str(p.get("name", "")).lower()), name)
        doc = (get(cfg, f"/projects/{q(pid)}") or {}).get("doc") or {}
        spec["files"] = [{"name": n, "sha256": k.removeprefix("sha256-")} for k, n in (doc.get("files") or {}).items()]
        spec.setdefault("printer", doc.get("printer"))
        spec.setdefault("process", doc.get("process"))
    elif a.get("url"):
        spec["files"] = [{"name": urllib.parse.urlparse(str(a["url"])).path.rsplit("/", 1)[-1] or "model.stl", "url": str(a["url"])}]
    if not spec.get("files"):
        raise Error("give a project with model files, or a url to a model file")
    if not spec.get("printer"):
        raise Error("give a printer profile (see pancake_get /printers)")
    return get(cfg, "/slices", spec, {"Prefer": "wait=60"})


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
    if name == "slice_model":
        if not cfg.get("allow_slice"):
            raise Error("slicing isn't allowed for this connection (turn it on in claudehomelab)")
        return slice_model(cfg, a)
    if name in ("send_to_printer", "printer_control") and not cfg.get("allow_print"):
        raise Error("printing isn't allowed for this connection (turn it on in claudehomelab)")
    if name == "send_to_printer":
        pid = printer_id(cfg, str(a["printer"]))
        return get(cfg, f"/slices/{q(a['id'])}/send", {"printer": pid, "start": a.get("start", True) is not False})
    if name == "printer_control":
        if a.get("action") not in ("pause", "resume", "stop"):
            raise Error("action must be pause, resume or stop")
        return get(cfg, f"/printer-connections/{q(printer_id(cfg, str(a['printer'])))}/control", {"action": a["action"]})
    raise Error(f"unknown tool {name}")


def check(cfg):
    about = get(cfg, "/about") or {}
    n = len((get(cfg, "/printer-connections") or {}).get("connections") or [])
    v = about.get("version") if isinstance(about, dict) else None
    return f"PancakeSlicer {v or '?'} with {n} printers"
