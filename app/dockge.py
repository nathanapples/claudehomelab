"""Built-in, read-only Dockge server.

Dockge has no API for other apps, so this reads what Dockge itself reads: the stacks
folder (mount it read-only) and, if you give it one, Docker through a read-only socket
proxy. It only lists and reads files and only sends GET requests to Docker.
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
INSTRUCTIONS = ("Read-only view of the Dockge stacks on this host: compose files, container status and logs. "
                "Start with list_stacks. Secrets are masked. Nothing here can change anything.")
COMPOSE_NAMES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
SECRET = re.compile(r"pass|secret|token|key|auth|cookie|credential|private|salt|dsn|webhook", re.I)
MASK = "********"
STACK = {"type": "string", "description": "Stack name, as listed by list_stacks"}


def schema(props=None, required=None):
    return {"type": "object", "properties": props or {}, "required": required or []}


TOOLS = [
    {"name": "list_stacks", "description": "Every Dockge stack with its services and, if Docker is connected, how many containers are running. Start here.",
     "inputSchema": schema()},
    {"name": "get_compose", "description": "A stack's compose file, with passwords and keys masked, plus the names (not values) of its .env variables.",
     "inputSchema": schema({"stack": STACK}, ["stack"])},
    {"name": "stack_status", "description": "Containers of one stack: state, health, image, ports and since when. Needs Docker connected.",
     "inputSchema": schema({"stack": STACK}, ["stack"])},
    {"name": "list_containers", "description": "Every container on this Docker host, in any stack or none. Needs Docker connected.",
     "inputSchema": schema({"all": {"type": "boolean", "description": "Include stopped containers", "default": True}})},
    {"name": "container_logs", "description": "Recent log lines of one container, by name or ID. Needs Docker connected.",
     "inputSchema": schema({"container": {"type": "string"}, "lines": {"type": "integer", "default": 200},
                            "since_minutes": {"type": "integer", "description": "Only lines from the last N minutes"}}, ["container"])},
]
for t in TOOLS:
    t["annotations"] = {"readOnlyHint": True, "openWorldHint": False}


class Error(Exception):
    pass


# ---------------------------------------------------------------- stacks folder

def stacks_dir(cfg):
    path = cfg.get("stacks_path") or "/stacks"
    if not os.path.isdir(path):
        raise Error(f"the stacks folder {path} isn't there. Mount your Dockge stacks folder there, read-only.")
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
        raise Error("Docker isn't connected. Add a read-only socket proxy address in the Dockge server's settings.")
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
        base = stacks_dir(cfg)
        running = {}
        docker_note = None
        if cfg.get("docker_url"):
            try:
                for c in containers(cfg):
                    if c["stack"]:
                        r = running.setdefault(c["stack"], [0, 0])
                        r[1] += 1
                        r[0] += c["state"] == "running"
            except Error as e:
                docker_note = str(e)
        stacks = []
        for n in sorted(os.listdir(base)):
            path = os.path.join(base, n)
            if not os.path.isdir(path) or not compose_file(path):
                continue
            _, data = load(path)
            item = {"stack": n, "services": sorted((data or {}).get("services") or {})}
            if n.lower() in running:
                item["containers_running"] = f"{running[n.lower()][0]} of {running[n.lower()][1]}"
            elif cfg.get("docker_url") and not docker_note:
                item["containers_running"] = "none"
            stacks.append(item)
        return {"stacks": stacks, **({"docker": docker_note} if docker_note else {})}
    if name == "get_compose":
        path = stack_path(cfg, a.get("stack"))
        text, data = load(path)
        if text is None:
            raise Error("this stack has no compose file")
        body = yaml.safe_dump(mask(data), sort_keys=False) if data is not None else mask_text(text)
        names = env_names(path)
        return body + ("\n# .env variables (values hidden): " + ", ".join(names) if names else "")
    if name == "stack_status":
        stack_path(cfg, a.get("stack"))
        return containers(cfg, a["stack"])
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
    base = stacks_dir(cfg)
    n = sum(1 for d in os.listdir(base) if compose_file(os.path.join(base, d)) if os.path.isdir(os.path.join(base, d)))
    msg = f"{n} stacks in {base}"
    if cfg.get("docker_url"):
        v = docker(cfg, "/version") or {}
        msg += f", Docker {v.get('Version', '?')}"
    else:
        msg += ", Docker not connected"
    return msg
