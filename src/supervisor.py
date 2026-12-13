#!/usr/bin/env python3
"""Keeps `claude remote-control` running and serves a small status page.

Runs as PID 1's child (compose init: true). Python standard library only.
  python3 supervisor.py         run the supervisor and the status page
  python3 supervisor.py setup   terminal fallback for sign-in and prompts (rc-setup);
                                the status page does the same from a browser
"""
import html
import json
import os
import pty
import pwd
import re
import select
import signal
import subprocess
import sys
import threading
import time
import fcntl
import struct
import termios
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HOME = os.environ.get("RC_HOME", "/home/claude")
WORKDIR = os.environ.get("RC_WORKDIR", "/workspace")
RC_NAME = os.environ.get("RC_NAME", "Homelab")
EXTRA_ARGS = os.environ.get("RC_EXTRA_ARGS", "").split()
PORT = int(os.environ.get("STATUS_PORT", "8099"))
TOKEN = os.environ.get("STATUS_TOKEN", "")
PUID = int(os.environ.get("PUID", "1000"))
PGID = int(os.environ.get("PGID", "1000"))
SETUP_RETRY = int(os.environ.get("RC_SETUP_RETRY_SECONDS", "900"))
VERSION = "dev"  # set from the VERSION file by make_compose.py
UPDATE_REPO = os.environ.get("UPDATE_REPO", "nathanapples/claudehomelab").strip()
UPDATE_CHECK = os.environ.get("UPDATE_CHECK", "true").lower() not in ("0", "false", "no")
MAX_BACKOFF = 300
STABLE_AFTER = 300  # a run this long resets the backoff
LOG_DIR = os.path.join(HOME, "rc-logs")
LOG_FILE = os.path.join(LOG_DIR, "remote-control.log")
PAUSE_FLAG = os.path.join(HOME, ".rc-paused")
TEMPLATE = "/opt/rc/CLAUDE.md"

ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]|[\x00-\x08\x0b-\x1f\x7f]")

# Questions Claude Code asks and waits on. They are answered from the status page.
QUESTIONS = [
    (re.compile(r"Enable Remote Control\?", re.I), "Claude Code asks: enable Remote Control?"),
    (re.compile(r"Trust .*\?", re.I), "Claude Code asks whether to trust the work folder"),
    (re.compile(r"Spawn mode for this project", re.I), "Claude Code asks which spawn mode to use"),
    (re.compile(r"\[y/N\]|\[Y/n\]|\(y/n\)", re.I), "Claude Code is asking a yes or no question"),
]
# Output that means it can't run until someone signs in. Also handled from the status page.
SIGNIN = [
    (re.compile(r"must be logged in|not logged in|requires a claude\.ai subscription|subscription auth|full-scope login token|run /login|Please run .*login", re.I), "Claude Code needs you to sign in"),
    (re.compile(r"session expired for trusted-device check|device is not enrolled", re.I), "Trusted Devices needs a fresh sign-in"),
]
URL_RE = re.compile(r"https://\S+")
# Best-effort hints only. Exact wording of these lines is not documented.
CONNECTED_HINT = re.compile(r"https://claude\.ai/code\S*")
DISCONNECT_HINT = re.compile(r"disconnected|reconnecting|could not reach|couldn't reach|giving up|connection (?:lost|failed)", re.I)


def now():
    return time.time()


def fmt_time(t):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else "never"


def fmt_dur(sec):
    sec = int(sec)
    d, sec = divmod(sec, 86400)
    h, sec = divmod(sec, 3600)
    m, s = divmod(sec, 60)
    return (f"{d}d " if d else "") + (f"{h}h " if h or d else "") + f"{m}m {s}s"


# ---------------------------------------------------------------- setup as root

def prepare_as_root():
    """Create the runtime user, fix folder ownership, then drop to PUID/PGID."""
    if os.geteuid() != 0:
        return
    try:
        pwd.getpwuid(PUID)
    except KeyError:
        subprocess.run(["groupadd", "-o", "-g", str(PGID), "claude"], check=False)
        subprocess.run(["useradd", "-o", "-u", str(PUID), "-g", str(PGID), "-d", HOME, "-M", "-s", "/bin/bash", "claude"], check=False)
    for path in (HOME, WORKDIR, LOG_DIR):
        os.makedirs(path, exist_ok=True)
    for root, dirs, files in os.walk(HOME):
        for name in [root] + [os.path.join(root, f) for f in files]:
            try:
                os.lchown(name, PUID, PGID)
            except OSError:
                pass
    try:
        os.chown(WORKDIR, PUID, PGID)
    except OSError:
        pass
    target = os.path.join(WORKDIR, "CLAUDE.md")
    if os.path.exists(TEMPLATE) and not os.path.exists(target):
        with open(TEMPLATE) as src, open(target, "w") as dst:
            dst.write(src.read())
        os.chown(target, PUID, PGID)
    os.setgroups([])
    os.setgid(PGID)
    os.setuid(PUID)


def child_env():
    env = dict(os.environ)
    env.update(HOME=HOME, USER="claude", LOGNAME="claude", TERM="xterm-256color",
               PATH="/usr/local/bin:/usr/bin:/bin:" + env.get("PATH", ""))
    # These turn Remote Control off, so never pass them through.
    for k in ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "CLAUDE_CODE_DISABLE_FEATURE_FLAGS",
              "DISABLE_GROWTHBOOK", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
              "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_BASE_URL"):
        env.pop(k, None)
    return env


def rc_command():
    return ["claude", "remote-control", "--spawn", "same-dir", "--name", RC_NAME] + EXTRA_ARGS


# ---------------------------------------------------------------- local MCP servers and APIs

MCP_STATE = os.path.join(HOME, ".rc-mcp-managed.json")
MCP_SLOTS = 5


def mcp_wanted():
    """MCP servers turned on in .env. A slot with no URL is skipped."""
    out = []
    url = os.environ.get("DOZZLE_MCP_URL", "").strip()
    if url:
        out.append(("dozzle", url, os.environ.get("DOZZLE_MCP_TOKEN", "").strip(), "Authorization", "Bearer "))
    for i in range(1, MCP_SLOTS + 1):
        url = os.environ.get(f"MCP_{i}_URL", "").strip()
        if not url:
            continue
        name = re.sub(r"[^A-Za-z0-9_-]", "-", os.environ.get(f"MCP_{i}_NAME", "").strip() or f"local-{i}")
        header = os.environ.get(f"MCP_{i}_HEADER", "").strip() or "Authorization"
        prefix = "Bearer " if header.lower() == "authorization" else ""
        out.append((name, url, os.environ.get(f"MCP_{i}_TOKEN", "").strip(), header, prefix))
    return out


def sync_mcp(log=print):
    """Register the wanted MCP servers for the claude user, and remove ones turned off since last time."""
    env = child_env()
    wanted = mcp_wanted()
    try:
        old = json.load(open(MCP_STATE))
    except (OSError, ValueError):
        old = []
    names = [w[0] for w in wanted]
    for name in sorted(set(old) | set(names)):
        subprocess.run(["claude", "mcp", "remove", "--scope", "user", name], env=env, cwd=WORKDIR,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    done = []
    for name, url, token, header, prefix in wanted:
        cfg = {"type": "http", "url": url}
        if token:
            cfg["headers"] = {header: prefix + token}
        r = subprocess.run(["claude", "mcp", "add-json", "--scope", "user", name, json.dumps(cfg)],
                           env=env, cwd=WORKDIR, capture_output=True, text=True, timeout=60)
        if r.returncode == 0:
            done.append(name)
            log(f"local tool connected: {name} ({urlparse(url).netloc})")
        else:
            # Don't echo the command: it holds the token.
            log(f"local tool {name} could not be added (exit {r.returncode})")
    try:
        with open(MCP_STATE, "w") as f:
            json.dump(done, f)
    except OSError:
        pass
    if not wanted:
        log("no local MCP servers set in .env")
    return done


def version_tuple(v):
    nums = re.findall(r"\d+", v or "")
    return tuple(int(n) for n in nums[:3]) if nums else ()


def claude_version():
    try:
        r = subprocess.run(["claude", "--version"], env=child_env(), capture_output=True, text=True, timeout=30)
        return (r.stdout or r.stderr).strip().splitlines()[0] if (r.stdout or r.stderr).strip() else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def check_for_update(sup):
    """Twice a day, compare this stack's version with the newest GitHub release."""
    import urllib.request
    import urllib.error
    url = f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest"
    while not sup.stopping:
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                       "User-Agent": "claude-rc-update-check"})
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.load(r)
            latest = data.get("tag_name", "")
            newer = bool(version_tuple(latest)) and version_tuple(latest) > version_tuple(VERSION)
            sup.set(latest_version=latest, update_available=newer,
                    release_url=data.get("html_url", ""), update_checked_at=now(), update_error="")
            if newer:
                sup.log(f"stack update available: {latest} (running {VERSION})", "supervisor")
        except (urllib.error.URLError, OSError, ValueError) as e:
            sup.set(update_checked_at=now(), update_error=str(e)[:200])
        for _ in range(12 * 3600 // 5):
            if sup.stopping:
                return
            time.sleep(5)


def proxmox_info():
    url = os.environ.get("PROXMOX_URL", "").strip()
    ok = bool(url and os.environ.get("PROXMOX_TOKEN_ID") and os.environ.get("PROXMOX_TOKEN_SECRET"))
    return url if ok else ""


def pve(argv):
    """Read-only Proxmox API helper: pve /nodes   pve /cluster/resources?type=vm"""
    import ssl
    import urllib.request
    import urllib.error
    base = os.environ.get("PROXMOX_URL", "").rstrip("/")
    tid = os.environ.get("PROXMOX_TOKEN_ID", "")
    secret = os.environ.get("PROXMOX_TOKEN_SECRET", "")
    if not (base and tid and secret):
        print("Proxmox isn't set up: PROXMOX_URL, PROXMOX_TOKEN_ID and PROXMOX_TOKEN_SECRET are needed in .env", file=sys.stderr)
        return 2
    if not argv or argv[0] in ("-h", "--help"):
        print("usage: pve PATH   (GET only), for example: pve /cluster/resources?type=vm")
        return 0
    path = argv[0] if argv[0].startswith("/") else "/" + argv[0]
    if not base.endswith("/api2/json"):
        base += "/api2/json"
    req = urllib.request.Request(base + path, method="GET",
                                 headers={"Authorization": f"PVEAPIToken={tid}={secret}"})
    ctx = None
    if os.environ.get("PROXMOX_VERIFY_TLS", "true").lower() in ("0", "false", "no"):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
            body = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        print(f"Proxmox answered {e.code}: {e.read().decode('utf-8', 'replace')[:500]}", file=sys.stderr)
        return 1
    except (urllib.error.URLError, OSError) as e:
        print(f"Couldn't reach Proxmox: {e}", file=sys.stderr)
        return 1
    try:
        print(json.dumps(json.loads(body).get("data"), indent=2))
    except ValueError:
        print(body)
    return 0


# ---------------------------------------------------------------- supervisor

class Supervisor:
    def __init__(self):
        self.lock = threading.Lock()
        self.lines = deque(maxlen=400)
        self.restart_event = threading.Event()
        self.login_event = threading.Event()
        self.master = None
        self.mode = "rc"
        self.stopping = False
        self.child = None
        self.s = dict(state="starting", detail="", pid=None, started_at=None, restarts=0,
                      last_exit_code=None, last_exit_at=None, setup_reason="", setup_at=None,
                      last_link_at=None, last_disconnect_line="", last_disconnect_at=None,
                      last_output_at=None, supervisor_started=now(), next_try_at=None,
                      local_tools=[], proxmox="", action="", prompt="", partial="", login_url="", version=VERSION, claude_version="",
                      latest_version="", update_available=False, release_url="",
                      update_checked_at=None, update_error="")

    def set(self, **kw):
        with self.lock:
            self.s.update(kw)

    def snapshot(self):
        with self.lock:
            snap = dict(self.s)
            snap["log_tail"] = list(self.lines)
        snap["paused"] = os.path.exists(PAUSE_FLAG)
        snap["uptime"] = (now() - snap["started_at"]) if snap["state"] == "running" and snap["started_at"] else 0
        return snap

    def log(self, text, source="rc"):
        stamp = time.strftime("%H:%M:%S")
        line = f"{stamp} [{source}] {text}"
        with self.lock:
            self.lines.append(line)
        try:
            if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 2_000_000:
                os.replace(LOG_FILE, LOG_FILE + ".1")
            with open(LOG_FILE, "a") as f:
                f.write(time.strftime("%Y-%m-%d ") + line + "\n")
        except OSError:
            pass
        print(line, flush=True)

    def handle_line(self, line):
        line = line.strip()
        if not line:
            return
        self.log(line)
        self.set(last_output_at=now())
        if CONNECTED_HINT.search(line):
            self.set(last_link_at=now())
            if self.mode == "rc" and self.s.get("state") == "running":
                self.set(detail="Remote Control process is running")
        if DISCONNECT_HINT.search(line):
            self.set(last_disconnect_line=line[:300], last_disconnect_at=now())
        if self.mode == "login":
            m = URL_RE.search(line)
            if m and not self.s.get("login_url"):
                self.set(login_url=m.group(0))

    def kill_child(self):
        p = self.child
        if not p or p.poll() is not None:
            return
        try:
            os.killpg(p.pid, signal.SIGTERM)
            p.wait(timeout=10)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        except OSError:
            pass

    def send_input(self, text):
        """Type into the waiting Claude Code process. Only while it asks something or a sign-in runs."""
        master = self.master
        if master is None or not (self.s.get("action") == "answer" or self.mode == "login"):
            return False
        try:
            os.write(master, text.encode())
        except OSError:
            return False
        if self.mode == "login":
            self.log("input sent to the sign-in", "supervisor")  # never log what was typed
            self.set(detail="Sent. Waiting for Claude Code.")
        else:
            self.log(f"answer sent from the status page: {text.strip()[:20] or '(Enter)'}", "supervisor")
            self.set(state="running", action="", detail="Answer sent. Waiting for Claude Code.")
        self.set(prompt="")
        return True

    def run_once(self, cmd, mode="rc"):
        """Run cmd in a terminal. Returns (signin_reason, seconds_ran)."""
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 140, 0, 0))
        self.log("starting: " + " ".join(cmd), "supervisor")
        try:
            p = subprocess.Popen(cmd, cwd=WORKDIR, env=child_env(), stdin=slave, stdout=slave,
                                 stderr=slave, start_new_session=True, close_fds=True)
        except OSError as e:
            os.close(master)
            os.close(slave)
            self.log(f"could not start claude: {e}", "supervisor")
            return None, 0
        os.close(slave)
        self.child = p
        self.master = master
        started = now()
        if mode == "rc":
            self.set(state="running", detail="Remote Control process is running", pid=p.pid,
                     started_at=started, next_try_at=None, action="", prompt="")
        buf = ""
        signin_reason = None
        recent = deque(maxlen=12)

        def check(text, waiting=False):
            """waiting=True for text with no newline after it yet, which is how a question looks."""
            nonlocal signin_reason
            if mode != "rc":
                return
            for pattern, reason in SIGNIN:
                if pattern.search(text) and not signin_reason:
                    signin_reason = reason
                    self.log(f"needs a person: {reason}", "supervisor")
                    self.kill_child()
                    return
            # A finished line counts as a question only if it ends like one; the echo of
            # an answered question ends with the answer instead.
            if self.s.get("action") != "answer" and (waiting or re.search(r"[?\])]\s*$", text)):
                for pattern, reason in QUESTIONS:
                    if pattern.search(text):
                        self.log(f"waiting for an answer on the status page: {reason}", "supervisor")
                        self.set(state="needs_setup", action="answer", detail=reason + ". Answer it below.",
                                 prompt="\n".join(list(recent)[-6:] + ([text.strip()] if text.strip() not in recent else [])))
                        return

        while True:
            if (self.stopping or self.restart_event.is_set() or os.path.exists(PAUSE_FLAG)
                    or (mode == "rc" and self.login_event.is_set())):
                self.kill_child()
            try:
                ready, _, _ = select.select([master], [], [], 1.0)
            except InterruptedError:
                ready = []
            if ready:
                try:
                    data = os.read(master, 65536)
                except OSError:
                    data = b""
                if data:
                    buf += ANSI.sub("", data.decode("utf-8", "replace").replace("\r", "\n"))
                    *done, buf = buf.split("\n")
                    for line in done:
                        self.handle_line(line)
                        if line.strip():
                            recent.append(line.strip())
                        check(line)
                    # a question usually has no newline after it
                    if buf.strip():
                        self.set(partial=buf.strip()[-300:])
                        if mode == "login":
                            m = URL_RE.search(buf)
                            if m and not self.s.get("login_url"):
                                self.set(login_url=m.group(0))
                        check(buf, waiting=True)
                    else:
                        self.set(partial="")
                elif p.poll() is not None:
                    break
            if p.poll() is not None and not ready:
                break
        self.master = None
        os.close(master)
        if buf.strip():
            self.handle_line(buf)
        code = p.wait()
        self.child = None
        ran = now() - started
        self.set(last_exit_code=code, last_exit_at=now(), pid=None, action="", prompt="", partial="")
        name = "sign-in" if mode == "login" else "remote-control"
        self.log(f"{name} exited with code {code} after {fmt_dur(ran)}", "supervisor")
        return signin_reason, ran

    def wait(self, seconds, state, detail):
        until = now() + seconds
        self.set(state=state, detail=detail, next_try_at=until,
                 action="signin" if state == "needs_setup" else "")
        while now() < until and not self.stopping:
            if self.restart_event.is_set() or self.login_event.is_set():
                return
            if state != "paused" and os.path.exists(PAUSE_FLAG):
                return
            time.sleep(1)

    def loop(self):
        backoff = 5
        was_paused = False
        while not self.stopping:
            if os.path.exists(PAUSE_FLAG):
                if not was_paused:
                    self.log("paused for setup", "supervisor")
                was_paused = True
                self.set(state="paused", detail="Paused while rc-setup runs", next_try_at=None)
                time.sleep(2)
                continue
            if was_paused:
                was_paused = False
                backoff = 5
                self.set(setup_reason="", setup_at=None)
                self.log("resuming", "supervisor")
            if self.login_event.is_set():
                self.login_event.clear()
                self.mode = "login"
                self.set(state="signing_in", action="signin_running", login_url="", next_try_at=None,
                         detail="Signing in. Open the sign-in link below, sign in with your claude.ai account, then paste the code it gives you into the box.")
                self.run_once(["claude", "auth", "login"], "login")
                if self.s.get("last_exit_code") not in (0, None):
                    self.log("sign-in didn't finish. Press Sign in to try again.", "supervisor")
                self.mode = "rc"
                self.set(login_url="", setup_reason="", setup_at=None)
                backoff = 5
                continue
            self.restart_event.clear()
            reason, ran = self.run_once(rc_command(), "rc")
            if self.stopping:
                break
            if self.login_event.is_set():
                continue
            if self.restart_event.is_set():
                self.set(restarts=self.s["restarts"] + 1)
                backoff = 5
                continue
            if os.path.exists(PAUSE_FLAG):
                continue
            self.set(restarts=self.s["restarts"] + 1)
            if reason:
                self.set(setup_reason=reason, setup_at=now())
                self.wait(SETUP_RETRY, "needs_setup",
                          f"{reason}. Press Sign in below. It also tries again on its own every {SETUP_RETRY // 60} minutes.")
                continue
            backoff = 5 if ran >= STABLE_AFTER else min(backoff * 2, MAX_BACKOFF)
            self.wait(backoff, "restarting", f"Stopped. Starting again in {backoff} seconds.")

    def stop(self, *_):
        self.stopping = True
        self.kill_child()


SUP = None

# ---------------------------------------------------------------- status page

PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
{refresh}
<title>Claude Remote Control</title>
<style>
body{{font:15px/1.45 system-ui,sans-serif;max-width:900px;margin:24px auto;padding:0 16px;color:#222;background:#fafafa}}
@media (prefers-color-scheme:dark){{body{{color:#ddd;background:#161616}} pre,table{{background:#1f1f1f!important}}}}
.badge{{display:inline-block;padding:4px 12px;border-radius:999px;font-weight:600;color:#fff;background:{color}}}
table{{border-collapse:collapse;width:100%;background:#fff;margin:16px 0}} td{{padding:6px 10px;border-bottom:1px solid #8883}}
td:first-child{{width:220px;opacity:.75}}
pre{{background:#fff;padding:12px;overflow:auto;max-height:480px;font-size:12px;white-space:pre-wrap}}
button{{font:inherit;padding:6px 14px;margin-right:8px;cursor:pointer}}
.panel{{border:2px solid #1565c0;border-radius:8px;padding:12px 16px;margin:12px 0}}
.panel pre{{max-height:200px}} .panel input[type=text]{{font:inherit;padding:6px;width:60%}}
.primary{{background:#1565c0;color:#fff;border:0;border-radius:4px}}
</style></head><body>
<h2>Claude Remote Control <span class="badge">{label}</span></h2>
<p>{detail}</p>
{panel}
<form method="post" style="display:inline" action="/restart{q}"><button>Restart Remote Control</button></form>
<form method="post" style="display:inline" action="/{toggle}{q}"><button>{toggle_label}</button></form>
<form method="post" style="display:inline" action="/signin{q}"><button>Sign in again</button></form>
<table>
<tr><td>Session name</td><td>{name}</td></tr>
<tr><td>Running for</td><td>{uptime}</td></tr>
<tr><td>Restarts since container start</td><td>{restarts}</td></tr>
<tr><td>Last exit</td><td>{last_exit}</td></tr>
<tr><td>Last session link seen</td><td>{link}</td></tr>
<tr><td>Last disconnect message</td><td>{disc}</td></tr>
<tr><td>Local tools</td><td>{tools}</td></tr>
<tr><td>Stack version</td><td>{version}</td></tr>
<tr><td>Claude Code version</td><td>{cc_version}</td></tr>
<tr><td>Container started</td><td>{sup}</td></tr>
</table>
<p style="opacity:.7">The real test of the connection is whether this computer shows as connected in Claude. This page only shows what the process on this host is doing. JSON: <a href="/api/status{q}">/api/status</a> &middot; full log: <a href="/logs{q}">/logs</a></p>
<h3>Recent output</h3><pre>{log}</pre>
</body></html>"""

def panel_html(snap, q):
    """The box that lets you answer Claude Code from the browser."""
    action = snap.get("action")
    qa = html.escape(q)
    screen = html.escape((snap.get("prompt") if action == "answer" else snap.get("partial")) or "")
    if action == "answer":
        return f"""<div class="panel"><b>Claude Code is waiting for an answer</b>
<pre>{screen or "(no text yet)"}</pre>
<form method="post" style="display:inline" action="/answer{qa}"><input type="hidden" name="text" value="y"><button class="primary">Yes</button></form>
<form method="post" style="display:inline" action="/answer{qa}"><input type="hidden" name="text" value="n"><button>No</button></form>
<form method="post" action="/answer{qa}" style="margin-top:8px"><input type="text" name="text" placeholder="Or type another answer" autocomplete="off"> <button>Send</button></form>
<form method="post" style="display:inline" action="/key{qa}"><input type="hidden" name="key" value="enter"><button>Press Enter</button></form>
</div>"""
    if action == "signin":
        return f"""<div class="panel"><b>Claude Code needs you to sign in</b>
<p>Press Sign in, then follow the link it shows.</p>
<form method="post" action="/signin{qa}"><button class="primary">Sign in</button></form></div>"""
    if action == "signin_running":
        url = snap.get("login_url") or ""
        link = (f'<p>1. Open this link and sign in with your claude.ai account:<br><a href="{html.escape(url)}" target="_blank" rel="noopener">{html.escape(url[:120])}{"..." if len(url) > 120 else ""}</a></p>'
                if url else "<p>Waiting for the sign-in link... this page updates when you reload it.</p>")
        return f"""<div class="panel"><b>Signing in</b>
{link}
<form method="post" action="/answer{qa}"><p>2. Paste the code it gives you:</p><input type="text" name="text" autocomplete="off"> <button class="primary">Send code</button></form>
<pre>{screen}</pre>
<form method="post" style="display:inline" action="/key{qa}"><input type="hidden" name="key" value="ctrl-c"><button>Cancel sign-in</button></form>
<a href="/{qa}">Reload</a></div>"""
    return ""


def version_html(snap):
    v = html.escape(snap.get("version") or VERSION)
    if snap.get("update_available"):
        link = snap.get("release_url") or f"https://github.com/{UPDATE_REPO}/releases/latest"
        return (f'{v} &middot; <b>update available: {html.escape(snap["latest_version"])}</b> '
                f'(<a href="{html.escape(link)}">release notes</a>)')
    if not UPDATE_CHECK:
        return v + " &middot; update check off"
    if snap.get("latest_version"):
        return v + " &middot; up to date"
    if snap.get("update_error"):
        return v + " &middot; couldn't check for updates"
    return v


LABELS = {
    "running": ("Running", "#2e7d32"),
    "restarting": ("Restarting", "#ef6c00"),
    "needs_setup": ("Needs you", "#c62828"),
    "paused": ("Paused", "#546e7a"),
    "starting": ("Starting", "#546e7a"),
    "signing_in": ("Signing in", "#1565c0"),
}


class Handler(BaseHTTPRequestHandler):
    server_version = "claude-rc-status"

    def log_message(self, *_):
        pass

    def authorized(self):
        if not TOKEN:
            return True
        q = parse_qs(urlparse(self.path).query)
        return q.get("token", [""])[0] == TOKEN

    def send(self, code, body, ctype="text/html; charset=utf-8"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def form(self):
        try:
            length = min(int(self.headers.get("Content-Length") or 0), 10000)
        except ValueError:
            length = 0
        data = parse_qs(self.rfile.read(length).decode("utf-8", "replace")) if length else {}
        return {k: v[0] for k, v in data.items()}

    def q(self):
        return f"?token={TOKEN}" if TOKEN else ""

    def do_GET(self):
        path = urlparse(self.path).path
        snap = SUP.snapshot()
        if path == "/healthz":
            ok = snap["state"] == "running"
            return self.send(200 if ok else 503, snap["state"] + "\n", "text/plain")
        if not self.authorized():
            return self.send(403, "Forbidden\n", "text/plain")
        if path == "/api/status":
            out = {k: v for k, v in snap.items() if k != "log_tail"}
            out["connected_hint"] = bool(snap["state"] == "running" and snap["last_link_at"]
                                         and (not snap["last_disconnect_at"] or snap["last_disconnect_at"] < snap["last_link_at"]))
            return self.send(200, json.dumps(out, indent=2), "application/json")
        if path == "/logs":
            try:
                with open(LOG_FILE, "rb") as f:
                    f.seek(0, 2)
                    f.seek(max(0, f.tell() - 200_000))
                    return self.send(200, f.read(), "text/plain; charset=utf-8")
            except OSError:
                return self.send(200, "No log yet.\n", "text/plain")
        if path != "/":
            return self.send(404, "Not found\n", "text/plain")
        label, color = LABELS.get(snap["state"], (snap["state"], "#546e7a"))
        exit_txt = "none yet" if snap["last_exit_at"] is None else f"code {snap['last_exit_code']} at {fmt_time(snap['last_exit_at'])}"
        disc = "none seen" if not snap["last_disconnect_at"] else f"{fmt_time(snap['last_disconnect_at'])}: {snap['last_disconnect_line']}"
        page = PAGE.format(
            color=color, label=label, detail=html.escape(snap["detail"]), q=self.q(),
            toggle="resume" if snap["paused"] else "pause",
            toggle_label="Resume" if snap["paused"] else "Pause",
            name=html.escape(RC_NAME), uptime=fmt_dur(snap["uptime"]) if snap["uptime"] else "not running",
            restarts=snap["restarts"], last_exit=exit_txt, link=fmt_time(snap["last_link_at"]),
            disc=html.escape(disc), sup=fmt_time(snap["supervisor_started"]),
            tools=html.escape(", ".join((snap.get("local_tools") or [])
                                        + (["proxmox (pve)"] if snap.get("proxmox") else [])) or "none set in .env"),
            refresh="" if snap.get("action") else '<meta http-equiv="refresh" content="15">',
            panel=panel_html(snap, self.q()),
            version=version_html(snap), cc_version=html.escape(snap.get("claude_version") or "unknown"),
            log=html.escape("\n".join(snap["log_tail"][-200:])) or "(no output yet)")
        return self.send(200, page)

    def do_POST(self):
        path = urlparse(self.path).path
        if not self.authorized():
            return self.send(403, "Forbidden\n", "text/plain")
        if path == "/restart":
            SUP.log("restart asked for from the status page", "supervisor")
            if os.path.exists(PAUSE_FLAG):
                os.remove(PAUSE_FLAG)
            SUP.restart_event.set()
        elif path == "/pause":
            open(PAUSE_FLAG, "w").close()
        elif path == "/resume":
            if os.path.exists(PAUSE_FLAG):
                os.remove(PAUSE_FLAG)
        elif path == "/signin":
            SUP.log("sign-in asked for from the status page", "supervisor")
            if os.path.exists(PAUSE_FLAG):
                os.remove(PAUSE_FLAG)
            SUP.login_event.set()
        elif path in ("/answer", "/key"):
            form = self.form()
            if path == "/answer":
                text = form.get("text", "").replace("\r", "").replace("\n", "")[:2000]
                SUP.send_input(text + "\r")
            else:
                key = {"enter": "\r", "ctrl-c": "\x03"}.get(form.get("key", ""))
                if key:
                    SUP.send_input(key)
            time.sleep(1.5)  # give Claude Code a moment so the next page shows its reply
        else:
            return self.send(404, "Not found\n", "text/plain")
        self.send_response(303)
        self.send_header("Location", "/" + self.q())
        self.end_headers()


# ---------------------------------------------------------------- one-time setup

def setup():
    prepare_as_root()
    os.environ.update(child_env())
    open(PAUSE_FLAG, "w").close()
    print("\nPaused the background Remote Control so it doesn't get in the way.")
    time.sleep(4)
    try:
        ans = input("Sign in to your claude.ai account now? Needed the first time and if it says to sign in again. [Y/n] ").strip().lower()
        if ans not in ("n", "no"):
            subprocess.call(["claude", "auth", "login"], cwd=WORKDIR, env=child_env())
        print("\nNext, Remote Control starts once in this terminal.")
        print("  - Answer y if it asks 'Enable Remote Control?' or 'Trust /workspace?'.")
        print("  - Once it shows a claude.ai/code link, press Ctrl+C.")
        input("Press Enter to start it. ")
        old = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            subprocess.call(rc_command(), cwd=WORKDIR, env=child_env(),
                            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        finally:
            signal.signal(signal.SIGINT, old)
    except (KeyboardInterrupt, EOFError):
        print()
    finally:
        if os.path.exists(PAUSE_FLAG):
            os.remove(PAUSE_FLAG)
    print("\nDone. The background Remote Control starts again within a few seconds. Check the status page.")


def main():
    global SUP
    if len(sys.argv) > 1 and sys.argv[1] == "setup":
        return setup()
    if len(sys.argv) > 1 and sys.argv[1] == "pve":
        return pve(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "sync-mcp":
        prepare_as_root()
        sync_mcp()
        return 0
    prepare_as_root()
    SUP = Supervisor()
    signal.signal(signal.SIGTERM, SUP.stop)
    signal.signal(signal.SIGINT, SUP.stop)
    if os.path.exists(PAUSE_FLAG):
        os.remove(PAUSE_FLAG)  # a setup that died half way shouldn't leave it paused forever
    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    SUP.log(f"status page listening on port {PORT}", "supervisor")
    try:
        tools = sync_mcp(lambda m: SUP.log(m, "supervisor"))
    except (OSError, subprocess.SubprocessError) as e:
        tools = []
        SUP.log(f"could not set up local MCP servers: {e}", "supervisor")
    SUP.set(local_tools=tools, proxmox=proxmox_info(), claude_version=claude_version())
    SUP.log(f"stack version {VERSION}, {SUP.s['claude_version']}", "supervisor")
    if UPDATE_CHECK and UPDATE_REPO:
        threading.Thread(target=check_for_update, args=(SUP,), daemon=True).start()
    if proxmox_info():
        SUP.log("Proxmox API is set up (pve command)", "supervisor")
    try:
        SUP.loop()
    finally:
        SUP.kill_child()
        httpd.shutdown()


if __name__ == "__main__":
    sys.exit(main())
