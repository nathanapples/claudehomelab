"""Built-in, read-only Dockge server.

Dockge has no API for other apps, so this asks Docker through a read-only socket proxy
(one per machine) which stacks run, their status and logs. If the stacks folder is
mounted read-only too, it can also read the compose files. GET requests and file reads only.
Values in .env files and secret-looking settings are never returned.
"""
import http.client
import json
import os
import re
import socket
import struct
import urllib.parse

try:
    import yaml
except ImportError:  # the image has python3-yaml; without it compose files come back as masked text
    yaml = None

NAME = "claudehomelab-dockge"
INSTRUCTIONS = ("Read-only view of the Dockge stacks on one Docker host: container status, logs and, if available, compose files. "
                "Start with list_stacks. Secrets are masked. Nothing here can change anything.")
COMPOSE_NAMES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
SECRET = re.compile(r"pass|secret|token|key|auth|cookie|credential|private|salt|dsn|webhook", re.I)
MASK = "********"
STACK = {"type": "string", "description": "Stack name, as listed by list_stacks"}


def schema(props=None, required=None):
    return {"type": "object", "properties": props or {}, "required": required or []}


TOOLS = [
    {"name": "list_stacks", "description": "Every stack on this host with its services and how many containers are running. Start here.",
     "inputSchema": schema()},
    {"name": "get_compose", "description": "A stack's compose file, with passwords and keys masked, plus the names (not values) of its .env variables. Only works if the stacks folder is mounted.",
     "inputSchema": schema({"stack": STACK}, ["stack"])},
    {"name": "stack_status", "description": "Containers of one stack: state, health, image, ports and since when.",
     "inputSchema": schema({"stack": STACK}, ["stack"])},
    {"name": "list_containers", "description": "Every container on this Docker host, in any stack or none.",
     "inputSchema": schema({"all": {"type": "boolean", "description": "Include stopped containers", "default": True}})},
    {"name": "container_logs", "description": "Recent log lines of one container, by name or ID.",
     "inputSchema": schema({"container": {"type": "string"}, "lines": {"type": "integer", "default": 200},
                            "since_minutes": {"type": "integer", "description": "Only lines from the last N minutes"}}, ["container"])},
]
for t in TOOLS:
    t["annotations"] = {"readOnlyHint": True, "openWorldHint": False}


class Error(Exception):
    pass


# ---------------------------------------------------------------- stacks folder

def stacks_dir(cfg):
    path = cfg.get("stacks_path")
    if not path:
        raise Error("compose files need the stacks folder mounted, and it isn't set for this server")
    if not os.path.isdir(path):
        raise Error(f"the stacks folder {path} isn't there")
    return path


def stack_path(cfg, name):
    name = str(name or "")
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", name):
        raise Error(f"bad stack name: {name!r}")
    path = os.path.join(stacks_dir(cfg), name)
    if not os.path.isdir(path):
        raise Error(f"no stack named {name}")
    return path


def compose_file(path):
    for n in COMPOSE_NAMES:
        f = os.path.join(path, n)
        if os.path.isfile(f):
            return f
    return None


def mask(obj, key=""):
    """Mask secret-looking values in parsed compose data."""
    if isinstance(obj, dict):
        return {k: (MASK if SECRET.search(str(k)) and isinstance(v, (str, int, float)) and str(v) else mask(v, str(k)))
                for k, v in obj.items()}
    if isinstance(obj, list):
        out = []
        for v in obj:
            if isinstance(v, str) and "=" in v and SECRET.search(v.split("=", 1)[0]):
                v = v.split("=", 1)[0] + "=" + MASK
            out.append(mask(v, key))
        return out
    if isinstance(obj, str) and re.search(r"://[^/\s:@]+:[^/\s@]+@", obj):
        return re.sub(r"(://[^/\s:@]+:)[^/\s@]+@", r"\1" + MASK + "@", obj)  # passwords inside URLs
    return obj


def mask_text(text):
    text = re.sub(r"(?im)^(\s*-?\s*[\w.-]*(?:" + SECRET.pattern + r")[\w.-]*\s*[:=]\s*).+$", r"\1" + MASK, text)
    return re.sub(r"(://[^/\s:@]+:)[^/\s@]+@", r"\1" + MASK + "@", text)


def load(path):
    f = compose_file(path)
    if not f:
        return None, None
    text = open(f, encoding="utf-8", errors="replace").read()
    data = None
    if yaml:
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError:
            data = None
    return text, data if isinstance(data, dict) else None


def env_names(path):
    try:
        lines = open(os.path.join(path, ".env"), encoding="utf-8", errors="replace").read().splitlines()
    except OSError:
        return []
    return [l.split("=", 1)[0].strip() for l in lines if "=" in l and not l.lstrip().startswith("#")]


# ---------------------------------------------------------------- Docker (GET only)

class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=30):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def docker(cfg, path, params=None, raw=False):
    url = (cfg.get("docker_url") or "").strip()
    if not url:
        raise Error("no Docker address set for this server")
    if params:
        path += "?" + urllib.parse.urlencode(params)
    u = urllib.parse.urlparse(url)
    if u.scheme == "unix":
        conn = UnixConnection(u.path)
    elif u.scheme in ("tcp", "http"):
        conn = http.client.HTTPConnection(u.hostname, u.port or 2375, timeout=30)
    elif u.scheme == "https":
        conn = http.client.HTTPSConnection(u.hostname, u.port or 2376, timeout=30)
    else:
        raise Error("Docker address must be like http://socket-proxy:2375 or unix:///var/run/docker.sock")
    try:
        conn.request("GET", path)
        r = conn.getresponse()
        body = r.read()
    except OSError as e:
        raise Error(f"couldn't reach Docker: {e}")
    finally:
        conn.close()
    if r.status >= 400:
        raise Error(f"Docker answered {r.status}: {body[:200].decode('utf-8', 'replace')}")
    return body if raw else json.loads(body or b"null")


def containers(cfg, stack=None, all_=True):
    params = {"all": 1 if all_ else 0}
    if stack:
        params["filters"] = json.dumps({"label": [f"com.docker.compose.project={stack.lower()}"]})
    out = []
    for c in docker(cfg, "/containers/json", params) or []:
        labels = c.get("Labels") or {}
        out.append({"name": (c.get("Names") or ["?"])[0].lstrip("/"), "state": c.get("State"), "status": c.get("Status"),
                    "image": c.get("Image"), "stack": labels.get("com.docker.compose.project"),
                    "service": labels.get("com.docker.compose.service"),
                    "ports": sorted({f"{p.get('PublicPort')}->{p.get('PrivatePort')}/{p.get('Type')}"
                                     for p in c.get("Ports") or [] if p.get("PublicPort")})})
    return out


def demux(raw):
    """Docker log streams have an 8-byte header per frame unless the container has a TTY."""
    if len(raw) < 8 or raw[0] not in (0, 1, 2) or raw[1:4] != b"\0\0\0":
        return raw.decode("utf-8", "replace")
    out, i = [], 0
    while i + 8 <= len(raw):
        size = struct.unpack(">I", raw[i + 4:i + 8])[0]
        out.append(raw[i + 8:i + 8 + size])
        i += 8 + size
    return b"".join(out).decode("utf-8", "replace")


# ---------------------------------------------------------------- tools

def call(cfg, name, a):
    if name == "list_stacks":
        stacks, notes = {}, []
        if cfg.get("docker_url"):
            try:
                for c in containers(cfg):
                    if c["stack"]:
                        st = stacks.setdefault(c["stack"], {"stack": c["stack"], "services": set(), "running": 0, "containers": 0})
                        st["services"].add(c["service"] or c["name"])
                        st["containers"] += 1
                        st["running"] += c["state"] == "running"
            except Error as e:
                notes.append(str(e))
        if cfg.get("stacks_path"):
            try:
                base = stacks_dir(cfg)
                for n in sorted(os.listdir(base)):
                    path = os.path.join(base, n)
                    if os.path.isdir(path) and compose_file(path):
                        _, data = load(path)
                        st = stacks.setdefault(n.lower(), {"stack": n, "services": set(), "running": 0, "containers": 0})
                        st["services"].update((data or {}).get("services") or {})
            except (Error, OSError) as e:
                notes.append(str(e))
        out = [{"stack": v["stack"], "services": sorted(v["services"]),
                "containers_running": f"{v['running']} of {v['containers']}"} for _, v in sorted(stacks.items())]
        return {"stacks": out, **({"notes": notes} if notes else {})}
    if name == "get_compose":
        path = stack_path(cfg, a.get("stack"))
        text, data = load(path)
        if text is None:
            raise Error("this stack has no compose file")
        body = yaml.safe_dump(mask(data), sort_keys=False) if data is not None else mask_text(text)
        names = env_names(path)
        return body + ("\n# .env variables (values hidden): " + ", ".join(names) if names else "")
    if name == "stack_status":
        stack = str(a.get("stack", ""))
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", stack):
            raise Error(f"bad stack name: {stack!r}")
        return containers(cfg, stack)
    if name == "list_containers":
        return containers(cfg, None, a.get("all", True) is not False)
    if name == "container_logs":
        cid = str(a.get("container", ""))
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", cid):
            raise Error(f"bad container name: {cid!r}")
        params = {"stdout": 1, "stderr": 1, "timestamps": 1, "tail": max(1, min(int(a.get("lines") or 200), 2000))}
        if a.get("since_minutes"):
            import time
            params["since"] = int(time.time()) - 60 * int(a["since_minutes"])
        return demux(docker(cfg, f"/containers/{cid}/logs", params, raw=True)) or "(no log lines)"
    raise Error(f"unknown tool {name}")


def check(cfg):
    """Quick test for the page."""
    found = []
    if cfg.get("docker_url"):
        v = docker(cfg, "/version") or {}
        n = len({c["stack"] for c in containers(cfg) if c["stack"]})
        found.append(f"Docker {v.get('Version', '?')} with {n} running stacks")
    if cfg.get("stacks_path"):
        base = stacks_dir(cfg)
        found.append(f"{sum(1 for d in os.listdir(base) if compose_file(os.path.join(base, d)))} compose files in {base}")
    return ", ".join(found)
