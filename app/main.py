#!/usr/bin/env python3
"""claudehomelab: runs local MCP servers behind one HTTP endpoint, managed from a web page,
and keeps Claude Code Remote Control running next to them (rc.py).

Python standard library only.
  stdio servers  (npx / uvx / any command) run under mcp-proxy, one process each,
                 on an internal port, and are reached at /mcp/NAME
  remote servers (anything that already speaks MCP over HTTP) are passed through
                 at /mcp/NAME with their token added, so clients only need the hub token
"""
import hashlib
import hmac
import http.client
import json
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import builtin
import komodo
import pancakeslicer
import proxmox
import rc

BUILTIN = {"proxmox": proxmox, "komodo": komodo, "pancakeslicer": pancakeslicer}

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CONFIG_DIR", "/config")
CONFIG = os.path.join(DATA, "servers.json")
PORT = int(os.environ.get("PORT", "8099"))
TOKEN = os.environ.get("APP_PASSWORD", "")
SESSION = hashlib.sha256(("claudehomelab:" + TOKEN).encode()).hexdigest()
REMOTE_CONTROL = os.environ.get("REMOTE_CONTROL", "true").lower() not in ("0", "false", "no", "off")
PAGE = os.path.join(HERE, "static", "index.html")
FIRST_PORT = 20000
MAX_BACKOFF = 300
try:
    VERSION = open(os.path.join(HERE, "VERSION")).read().strip()
except OSError:
    VERSION = "dev"

SUP = None
CLAUDE_SYNC = threading.Event()

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
SECRET_KEY = re.compile(r"token|secret|key|password|passwd|auth|cookie", re.I)
MASK = "********"
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "host", "content-length", "authorization", "cookie"}

PRESETS = [
    {"name": "proxmox", "kind": "proxmox", "url": "https://192.168.1.5:8006", "token_id": "claude@pve!homelab",
     "token_secret": "", "verify_tls": False, "description": "Proxmox nodes, VMs, containers, storage, backups and tasks (read-only)"},
    {"name": "komodo", "kind": "komodo", "url": "http://192.168.1.5:9120", "api_key": "", "api_secret": "",
     "verify_tls": True, "description": "Komodo servers, stacks, deployments, containers and logs (read-only)"},
    {"name": "pancakeslicer", "kind": "pancakeslicer", "url": "http://192.168.1.5:6868", "token": "",
     "description": "PancakeSlicer printers, printer status and slice jobs"},
    {"name": "dozzle", "kind": "remote", "url": "http://dozzle:8080/api/mcp", "token": "",
     "description": "Dozzle's own MCP server: containers and logs on every host Dozzle watches"},
]


def now():
    return time.time()


def log(text):
    print(time.strftime("%H:%M:%S ") + text, flush=True)


# ---------------------------------------------------------------- config

class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.servers = {}
        try:
            for s in json.load(open(CONFIG)).get("servers", []):
                self.servers[s["name"]] = s
        except (OSError, ValueError, KeyError):
            pass

    def save(self):
        with self.lock:
            tmp = CONFIG + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"servers": list(self.servers.values())}, f, indent=2)
            os.chmod(tmp, 0o600)
            os.replace(tmp, CONFIG)


def clean(body, old=None):
    """Check and normalize a server definition from the page. Raises ValueError."""
    name = str(body.get("name", "")).strip().lower()
    if not NAME_RE.match(name):
        raise ValueError("Name must be lowercase letters, digits, - or _, up to 40 characters")
    kind = body.get("kind", "stdio")
    if kind not in ("stdio", "remote", "proxmox", "komodo", "pancakeslicer"):
        raise ValueError("Kind must be stdio, remote, proxmox, komodo or pancakeslicer")
    s = {"name": name, "kind": kind, "enabled": bool(body.get("enabled", True)),
         "description": str(body.get("description", ""))[:200]}
    old = old or {}
    if kind == "stdio":
        cmd = str(body.get("command", "")).strip()
        if not cmd:
            raise ValueError("A stdio server needs a command, for example npx or uvx")
        args = body.get("args", [])
        if isinstance(args, str):
            args = shlex.split(args)
        s["command"] = cmd
        s["args"] = [str(a) for a in args]
        env = {}
        for k, v in (body.get("env") or {}).items():
            k = str(k).strip()
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", k):
                raise ValueError(f"Bad environment variable name: {k}")
            v = str(v)
            env[k] = old.get("env", {}).get(k, "") if v == MASK else v
        s["env"] = env
    elif kind == "komodo":
        url = str(body.get("url", "")).strip().rstrip("/")
        if urlparse(url).scheme not in ("http", "https"):
            raise ValueError("Komodo needs its address, for example http://192.168.1.5:9120")
        key = str(body.get("api_key", "")).strip()
        sec = str(body.get("api_secret", "")).strip()
        sec = old.get("api_secret", "") if sec == MASK else sec
        if not key or not sec:
            raise ValueError("Paste the API key and secret from Komodo")
        s.update(url=url, api_key=key, api_secret=sec)
    elif kind == "pancakeslicer":
        url = str(body.get("url", "")).strip().rstrip("/")
        if urlparse(url).scheme not in ("http", "https"):
            raise ValueError("PancakeSlicer needs its address, for example http://192.168.1.5:6868")
        tok = str(body.get("token", "")).strip()
        s.update(url=url, token=old.get("token", "") if tok == MASK else tok, allow_print=bool(body.get("allow_print")),
                 allow_slice=bool(body.get("allow_slice")))
    elif kind == "proxmox":
        url = str(body.get("url", "")).strip().rstrip("/")
        if urlparse(url).scheme not in ("http", "https"):
            raise ValueError("Proxmox needs its address, for example https://192.168.1.5:8006")
        tid = str(body.get("token_id", "")).strip()
        if not re.match(r"^[^@\s]+@[^!\s]+![^\s]+$", tid):
            raise ValueError("Token ID looks like claude@pve!homelab")
        sec = str(body.get("token_secret", "")).strip()
        sec = old.get("token_secret", "") if sec == MASK else sec
        if not sec:
            raise ValueError("Paste the token secret Proxmox showed when you made the token")
        s.update(url=url, token_id=tid, token_secret=sec, verify_tls=bool(body.get("verify_tls", True)))
    else:
        url = str(body.get("url", "")).strip()
        if urlparse(url).scheme not in ("http", "https"):
            raise ValueError("A remote server needs an http or https URL")
        s["url"] = url
        tok = str(body.get("token", ""))
        s["token"] = old.get("token", "") if tok == MASK else tok
        s["header"] = str(body.get("header", "")).strip() or "Authorization"
    return s


def public(s):
    """A server definition with secrets masked, safe to send to the page."""
    out = dict(s)
    if "env" in out:
        out["env"] = {k: (MASK if v and SECRET_KEY.search(k) else v) for k, v in out["env"].items()}
    for k in ("token", "token_secret", "api_secret"):
        if out.get(k):
            out[k] = MASK
    return out


# ---------------------------------------------------------------- processes

class Proc:
    def __init__(self, name, port):
        self.name = name
        self.port = port
        self.popen = None
        self.logs = deque(maxlen=1000)
        self.state = "stopped"
        self.detail = ""
        self.started_at = None
        self.restarts = 0
        self.last_exit = None
        self.backoff = 2
        self.want = False
        self.next_try = None

    def add(self, line):
        self.logs.append(time.strftime("%H:%M:%S ") + line.rstrip())


class Hub:
    def __init__(self, store):
        self.store = store
        self.lock = threading.RLock()
        self.procs = {}
        self.stopping = False

    def port_for(self, name):
        used = {p.port for p in self.procs.values()}
        port = FIRST_PORT
        while port in used:
            port += 1
        return port

    def proc(self, name):
        with self.lock:
            p = self.procs.get(name)
            if not p:
                p = self.procs[name] = Proc(name, self.port_for(name))
            return p

    def start(self, name):
        s = self.store.servers.get(name)
        if not s:
            return
        p = self.proc(name)
        p.want = True
        if s["kind"] not in ("stdio", "remote") and s["kind"] not in BUILTIN:
            p.state, p.detail = "failed", f"{s['kind']} servers aren't supported any more; delete this one"
            return
        if s["kind"] != "stdio":
            p.detail = ("passed through to " if s["kind"] == "remote" else "built in, read-only: ") + urlparse(s["url"]).netloc
            p.state = "running"
            p.started_at = now()
            return
        with self.lock:
            if p.popen and p.popen.poll() is None:
                return
            env = dict(os.environ)
            env.pop("APP_PASSWORD", None)
            env.update(s.get("env", {}))
            cmd = ["mcp-proxy", "--host", "127.0.0.1", "--port", str(p.port), "--pass-environment",
                   "--", s["command"]] + s.get("args", [])
            p.add("starting: " + " ".join(shlex.quote(c) for c in [s["command"]] + s.get("args", [])))
            try:
                p.popen = subprocess.Popen(cmd, env=env, cwd=os.path.join(DATA, "files"), stdin=subprocess.DEVNULL,
                                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                           errors="replace", start_new_session=True)
            except OSError as e:
                p.state, p.detail = "failed", str(e)
                p.add(f"could not start: {e}")
                return
            p.state, p.detail, p.started_at, p.next_try = "starting", "waiting for the server to answer", now(), None
            threading.Thread(target=self._read, args=(p, p.popen), daemon=True).start()
            threading.Thread(target=self._ready, args=(p, p.popen), daemon=True).start()

    def _read(self, p, popen):
        for line in popen.stdout:
            p.add(line)
        code = popen.wait()
        with self.lock:
            if p.popen is not popen:
                return
            p.last_exit = {"code": code, "at": now()}
            ran = now() - (p.started_at or now())
            if not p.want or self.stopping:
                p.state, p.detail = "stopped", ""
                p.add(f"stopped (exit {code})")
                return
            if ran > 300:
                p.backoff = 2
            p.restarts += 1
            p.next_try = now() + p.backoff
            p.state, p.detail = "crashed", f"exited with code {code}, retrying in {p.backoff}s"
            p.add(f"exited with code {code}, retrying in {p.backoff}s")
            p.backoff = min(p.backoff * 2, MAX_BACKOFF)

    def _ready(self, p, popen):
        """Running once mcp-proxy accepts connections on its port (npx and uvx may download first)."""
        deadline = now() + 600
        while now() < deadline and popen.poll() is None and p.popen is popen:
            try:
                with socket.create_connection(("127.0.0.1", p.port), timeout=1):
                    p.state, p.detail = "running", ""
                    p.add("ready")
                    return
            except OSError:
                time.sleep(1)

    def stop(self, name, forget=False):
        with self.lock:
            p = self.procs.get(name)
            if not p:
                return
            p.want = False
            p.next_try = None
            popen = p.popen
            p.state, p.detail = "stopped", ""
        if popen and popen.poll() is None:
            try:
                os.killpg(popen.pid, signal.SIGTERM)
                popen.wait(10)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    os.killpg(popen.pid, signal.SIGKILL)
                except OSError:
                    pass
        if forget:
            with self.lock:
                self.procs.pop(name, None)

    def restart(self, name):
        self.stop(name)
        p = self.proc(name)
        p.backoff = 2
        self.start(name)

    def watch(self):
        """Restart crashed servers when their backoff runs out."""
        while not self.stopping:
            with self.lock:
                due = [p.name for p in self.procs.values() if p.want and p.next_try and now() >= p.next_try]
            for name in due:
                self.start(name)
            time.sleep(1)

    def status(self, name):
        p = self.procs.get(name)
        if not p:
            return {"state": "stopped", "detail": "", "restarts": 0, "uptime": 0, "last_exit": None}
        up = now() - p.started_at if p.state == "running" and p.started_at else 0
        return {"state": p.state, "detail": p.detail, "restarts": p.restarts, "uptime": int(up),
                "last_exit": p.last_exit, "pid": p.popen.pid if p.popen and p.popen.poll() is None else None}

    def target(self, name):
        """(scheme, host, port, path, extra headers) to reach a server, or None."""
        s = self.store.servers.get(name)
        p = self.procs.get(name)
        if not s or not p or p.state not in ("running", "starting"):
            return None
        if s["kind"] == "remote":
            u = urlparse(s["url"])
            headers = {}
            if s.get("token"):
                h = s.get("header") or "Authorization"
                headers[h] = ("Bearer " if h.lower() == "authorization" else "") + s["token"]
            path = (u.path or "/") + ("?" + u.query if u.query else "")
            return u.scheme, u.hostname, u.port or (443 if u.scheme == "https" else 80), path, headers
        return "http", "127.0.0.1", p.port, "/mcp", {}

    def shutdown(self, *_):
        self.stopping = True
        for name in list(self.procs):
            self.stop(name)
        sys.exit(0)


# ---------------------------------------------------------------- MCP calls from the hub itself

def rpc_list_tools(hub, name, timeout=60):
    """Run initialize + tools/list against a server through its target, like a client would."""
    t = hub.target(name)
    if not t:
        raise RuntimeError("server isn't running")
    scheme, host, port, path, extra = t
    session = None

    def call(msg, notify=False):
        nonlocal session
        Conn = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        c = Conn(host, port, timeout=timeout)
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
             "MCP-Protocol-Version": "2025-06-18", **extra}
        if session:
            h["Mcp-Session-Id"] = session
        c.request("POST", path, body=json.dumps(msg), headers=h)
        r = c.getresponse()
        session = r.getheader("Mcp-Session-Id") or session
        if r.status >= 400:
            raise RuntimeError(f"server answered HTTP {r.status}: {r.read(300).decode('utf-8', 'replace')}")
        if notify:
            r.read()
            c.close()
            return None
        ctype = r.getheader("Content-Type", "")
        try:
            if "text/event-stream" in ctype:
                for raw in r:
                    line = raw.decode("utf-8", "replace").strip()
                    if line.startswith("data:"):
                        data = json.loads(line[5:].strip())
                        if data.get("id") == msg.get("id"):
                            return data
                raise RuntimeError("stream ended without an answer")
            return json.loads(r.read())
        finally:
            c.close()

    init = call({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "claudehomelab", "version": VERSION}}})
    if "error" in init:
        raise RuntimeError(init["error"].get("message", "initialize failed"))
    call({"jsonrpc": "2.0", "method": "notifications/initialized"}, notify=True)
    res = call({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    if "error" in res:
        raise RuntimeError(res["error"].get("message", "tools/list failed"))
    info = init.get("result", {}).get("serverInfo", {})
    tools = [{"name": t.get("name"), "description": (t.get("description") or "").strip().split("\n")[0][:200]}
             for t in res.get("result", {}).get("tools", [])]
    return {"server": info, "tools": tools}


# ---------------------------------------------------------------- web

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "claudehomelab"

    def log_message(self, *_):
        pass

    # ---- helpers
    def q(self):
        return parse_qs(urlparse(self.path).query)

    def given_token(self):
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        t = self.q().get("token", [""])[0]
        if t:
            return t
        return ""

    def cookie(self):
        for part in self.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "chl_session":
                return v
        return ""

    def authorized(self):
        if not TOKEN:
            return True
        return hmac.compare_digest(self.given_token(), TOKEN) or hmac.compare_digest(self.cookie(), SESSION)

    def send(self, code, body, ctype="application/json", headers=None):
        if not isinstance(body, (bytes, str)):
            body = json.dumps(body)
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def json_body(self):
        try:
            return json.loads(self.body() or b"{}")
        except ValueError:
            return {}

    def route(self):
        return [p for p in urlparse(self.path).path.split("/") if p]

    # ---- dispatch
    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def do_OPTIONS(self):
        self.send(204, b"", headers={"Allow": "GET, POST, PUT, DELETE, OPTIONS"})

    def dispatch(self, method):
        parts = self.route()
        if parts == ["healthz"]:
            return self.send(200, {"ok": True})
        if not parts and method == "GET":
            return self.page()  # the page asks for the password itself
        if parts == ["api", "login"] and method == "POST":
            ok = not TOKEN or hmac.compare_digest(str(self.json_body().get("password", "")), TOKEN)
            if not ok:
                time.sleep(1)
                return self.send(401, {"error": "Wrong password"})
            return self.send(200, {"ok": True}, headers={
                "Set-Cookie": f"chl_session={SESSION}; Path=/; HttpOnly; SameSite=Strict; Max-Age=31536000"})
        if not self.authorized():
            if parts and parts[0] == "mcp":
                return self.send(401, {"error": "missing or wrong password"}, headers={"WWW-Authenticate": "Bearer"})
            return self.send(401, {"error": "login needed"})
        try:
            if parts and parts[0] == "mcp" and len(parts) >= 2:
                return self.proxy(method, parts[1], parts[2:])
            if parts and parts[0] == "api":
                return self.api(method, parts[1:])
            self.send(404, {"error": "not found"})
        except (BrokenPipeError, ConnectionResetError):
            pass

    def page(self):
        try:
            body = open(PAGE, encoding="utf-8").read().replace("__VERSION__", VERSION)
        except OSError:
            body = "<p>index.html is missing</p>"
        self.send(200, body, "text/html; charset=utf-8")

    # ---- API
    def api(self, method, parts):
        store = STORE
        if parts == ["info"] and method == "GET":
            return self.send(200, {"version": VERSION, "password_set": bool(TOKEN), "remote_control": bool(SUP),
                                   "public_url": os.environ.get("PUBLIC_URL", "").rstrip("/")})
        if parts and parts[0] == "rc":
            return self.rc(method, parts[1:])
        if parts == ["presets"] and method == "GET":
            return self.send(200, PRESETS)
        if parts == ["servers"] and method == "GET":
            with store.lock:
                out = [dict(public(s), status=HUB.status(n)) for n, s in sorted(store.servers.items())]
            return self.send(200, out)
        if parts == ["servers"] and method == "POST":
            body = self.json_body()
            try:
                s = clean(body)
            except ValueError as e:
                return self.send(400, {"error": str(e)})
            with store.lock:
                if s["name"] in store.servers:
                    return self.send(409, {"error": f"A server named {s['name']} already exists"})
                store.servers[s["name"]] = s
                store.save()
            CLAUDE_SYNC.set()
            if s["enabled"]:
                HUB.start(s["name"])
            return self.send(201, public(s))
        if len(parts) >= 2 and parts[0] == "servers":
            name = parts[1]
            with store.lock:
                s = store.servers.get(name)
            if not s:
                return self.send(404, {"error": f"No server named {name}"})
            action = parts[2] if len(parts) > 2 else ""
            if not action and method == "PUT":
                body = self.json_body()
                body["name"] = name  # renaming isn't supported; delete and add instead
                try:
                    new = clean(body, s)
                except ValueError as e:
                    return self.send(400, {"error": str(e)})
                with store.lock:
                    store.servers[name] = new
                    store.save()
                CLAUDE_SYNC.set()
                HUB.stop(name)
                if new["enabled"]:
                    HUB.restart(name)
                return self.send(200, public(new))
            if not action and method == "DELETE":
                HUB.stop(name, forget=True)
                with store.lock:
                    store.servers.pop(name, None)
                    store.save()
                CLAUDE_SYNC.set()
                return self.send(200, {"deleted": name})
            if action in ("start", "stop", "restart") and method == "POST":
                with store.lock:
                    s["enabled"] = action != "stop"
                    store.save()
                CLAUDE_SYNC.set()
                getattr(HUB, action)(name)
                return self.send(200, HUB.status(name))
            if action == "logs" and method == "GET":
                p = HUB.procs.get(name)
                return self.send(200, {"lines": list(p.logs) if p else []})
            if action == "tools" and method == "GET" and s["kind"] in BUILTIN:
                mod = BUILTIN[s["kind"]]
                try:
                    found = mod.check(s)
                except (mod.Error, OSError, ValueError) as e:
                    return self.send(502, {"error": str(e)})
                return self.send(200, {"server": {"name": f"Built-in {s['kind'].capitalize()}", "version": "found " + found},
                                       "tools": [{"name": t["name"], "description": t["description"]}
                                                 for t in (mod.tools(s) if hasattr(mod, "tools") else mod.TOOLS)]})
            if action == "tools" and method == "GET":
                try:
                    return self.send(200, rpc_list_tools(HUB, name))
                except (RuntimeError, OSError, ValueError, http.client.HTTPException) as e:
                    return self.send(502, {"error": str(e)})
        self.send(404, {"error": "not found"})

    # ---- Remote Control
    def rc(self, method, parts):
        if not SUP:
            return self.send(404, {"error": "Remote Control is turned off (REMOTE_CONTROL=false)"})
        if parts == [] and method == "GET":
            snap = SUP.snapshot()
            snap["log_tail"] = snap["log_tail"][-200:]
            snap["name"] = rc.house_name()
            return self.send(200, snap)
        if method != "POST" or len(parts) != 1:
            return self.send(404, {"error": "not found"})
        action = parts[0]
        if action == "name":
            name = " ".join(str(self.json_body().get("name", "")).split())[:60]
            if not name:
                return self.send(400, {"error": "Give the house a name"})
            rc.set_house_name(name)
            SUP.log(f"house name set to {name}", "supervisor")
            CLAUDE_SYNC.set()  # rewrites CLAUDE.md and restarts Remote Control with the new name
            return self.send(200, {"ok": True})
        if action in ("restart", "signin", "resume") and os.path.exists(rc.PAUSE_FLAG):
            os.remove(rc.PAUSE_FLAG)
        if action == "restart":
            SUP.log("restart asked for from the web page", "supervisor")
            SUP.restart_event.set()
        elif action == "pause":
            open(rc.PAUSE_FLAG, "w").close()
        elif action == "resume":
            pass
        elif action == "signin":
            SUP.log("sign-in asked for from the web page", "supervisor")
            SUP.login_event.set()
        elif action == "answer":
            text = str(self.json_body().get("text", "")).replace("\r", "").replace("\n", "")[:2000]
            SUP.send_input(text + "\r")
            time.sleep(1.5)  # give Claude Code a moment so the page shows its reply
        elif action == "key":
            key = self.json_body().get("key", "")
            if key == "dismiss":
                SUP.dismiss()
            elif key in ("enter", "esc", "ctrl-c"):
                SUP.send_input({"enter": "\r", "esc": "\x1b", "ctrl-c": "\x03"}[key])
            time.sleep(1.5)
        else:
            return self.send(404, {"error": "not found"})
        return self.send(200, {"ok": True})

    # ---- gateway
    def builtin(self, method, s):
        """MCP over HTTP for the built-in servers: plain JSON answers, no sessions."""
        if method != "POST":
            return self.send(405, {"error": "use POST"}, headers={"Allow": "POST"})
        try:
            msg = json.loads(self.body() or b"null")
        except ValueError:
            return self.send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
        if isinstance(msg, list):
            out = [r for r in (builtin.handle(BUILTIN[s["kind"]], s, m, VERSION) for m in msg) if r]
        else:
            out = builtin.handle(BUILTIN[s["kind"]], s, msg, VERSION)
        if not out:
            return self.send(202, b"")
        return self.send(200, out)

    def proxy(self, method, name, rest):
        s = STORE.servers.get(name)
        if s and s["kind"] in BUILTIN:
            p = HUB.procs.get(name)
            if not p or p.state != "running":
                return self.send(503, {"error": f"{name} is stopped"})
            return self.builtin(method, s)
        t = HUB.target(name)
        if not t:
            known = name in STORE.servers
            return self.send(503 if known else 404,
                             {"error": f"{name} isn't running" if known else f"No server named {name}"})
        scheme, host, port, path, extra = t
        if rest:
            path = path.rstrip("/") + "/" + "/".join(rest)
        query = urlparse(self.path).query
        if query:
            q = "&".join(p for p in query.split("&") if not p.startswith("token="))
            if q:
                path += ("&" if "?" in path else "?") + q
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        headers.update(extra)
        body = self.body() if method in ("POST", "PUT") else None
        Conn = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        conn = Conn(host, port, timeout=3600)
        try:
            conn.request(method, path, body=body, headers=headers)
            r = conn.getresponse()
        except (OSError, http.client.HTTPException) as e:
            conn.close()
            return self.send(502, {"error": f"couldn't reach {name}: {e}"})
        try:
            self.send_response(r.status)
            length = r.getheader("Content-Length")
            for k, v in r.getheaders():
                if k.lower() not in HOP and k.lower() != "set-cookie":
                    self.send_header(k, v)
            if length is not None:
                self.send_header("Content-Length", length)
                self.end_headers()
                self.wfile.write(r.read())
                return
            # Streamed answers (Server-Sent Events): pass each piece on as it arrives.
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            while True:
                chunk = r.read1(65536)
                if not chunk:
                    break
                self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        finally:
            conn.close()


# ---------------------------------------------------------------- main

def sync_claude():
    """Give Claude Code the enabled servers and rewrite its notes (CLAUDE.md)."""
    with STORE.lock:
        on = [(n, s.get("description", "")) for n, s in sorted(STORE.servers.items()) if s.get("enabled")]
    try:
        rc.write_notes(on)
        tools = rc.sync_mcp([(n, f"http://127.0.0.1:{PORT}/mcp/{n}", TOKEN) for n, _ in on],
                            lambda m: SUP.log(m, "supervisor"))
        SUP.set(local_tools=tools)
    except (OSError, subprocess.SubprocessError) as e:
        SUP.log(f"couldn't update Claude's MCP servers: {e}", "supervisor")


def claude_sync():
    """After servers change, update Claude and restart Remote Control so new sessions get them."""
    while not HUB.stopping:
        CLAUDE_SYNC.wait()
        time.sleep(3)  # let a burst of changes settle
        CLAUDE_SYNC.clear()
        sync_claude()
        if SUP.mode == "rc":  # never cut off a sign-in
            SUP.log("apps or house name changed, restarting Remote Control so Claude gets them", "supervisor")
            SUP.restart_event.set()


def main():
    global STORE, HUB, SUP
    os.makedirs(os.path.join(DATA, "files"), exist_ok=True)
    cache = os.path.join(DATA, "cache")
    os.environ.setdefault("npm_config_cache", os.path.join(cache, "npm"))
    os.environ.setdefault("UV_CACHE_DIR", os.path.join(cache, "uv"))
    os.environ.setdefault("UV_TOOL_DIR", os.path.join(cache, "uv-tools"))
    STORE = Store()
    HUB = Hub(STORE)

    def shutdown(*_):
        if SUP:
            SUP.stop()
        HUB.shutdown()
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    threading.Thread(target=HUB.watch, daemon=True).start()
    for name, s in sorted(STORE.servers.items()):
        if s.get("enabled"):
            HUB.start(name)
    if REMOTE_CONTROL:
        rc.prepare()
        SUP = rc.Supervisor()
        sync_claude()  # before Remote Control starts, so its first session has every app
        threading.Thread(target=SUP.loop, daemon=True).start()
        threading.Thread(target=lambda: SUP.set(claude_version=rc.claude_version()), daemon=True).start()
        threading.Thread(target=claude_sync, daemon=True).start()
    if not TOKEN:
        log("warning: APP_PASSWORD isn't set, so anyone who can reach this port can run commands in this container")
    log(f"claudehomelab {VERSION} listening on port {PORT} with {len(STORE.servers)} MCP server(s)")
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
