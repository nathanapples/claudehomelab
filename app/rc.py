"""Claude Code Remote Control, kept running inside the container.

Started by main.py in a thread when REMOTE_CONTROL isn't false. Signing in and
Claude Code's one-time questions are answered from the Remote Control tab.
"""
import json
import os
import pty
import re
import select
import signal
import subprocess
import threading
import time
import fcntl
import struct
import termios
from collections import deque

CONFIG = os.environ.get("CONFIG_DIR", "/config")
HOME = os.environ.get("HOME", os.path.join(CONFIG, "home"))
WORKDIR = os.environ.get("RC_WORKDIR", os.path.join(CONFIG, "workspace"))
RC_NAME = os.environ.get("RC_NAME", "Homelab")
SETTINGS = os.path.join(CONFIG, "settings.json")
EXTRA_ARGS = os.environ.get("RC_EXTRA_ARGS", "").split()
SETUP_RETRY = 900
MAX_BACKOFF = 300
STABLE_AFTER = 300  # a run this long resets the backoff
LOG_DIR = os.path.join(CONFIG, "logs")
LOG_FILE = os.path.join(LOG_DIR, "remote-control.log")
PAUSE_FLAG = os.path.join(CONFIG, ".rc-paused")
TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "CLAUDE.md")
MCP_STATE = os.path.join(CONFIG, ".rc-mcp-managed.json")

ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]|[\x00-\x08\x0b-\x1f\x7f]")

# Questions Claude Code asks and waits on. They are answered from the web page.
QUESTIONS = [
    (re.compile(r"Enable Remote Control\?", re.I), "Claude Code asks: enable Remote Control?"),
    (re.compile(r"Trust .*\?", re.I), "Claude Code asks whether to trust the work folder"),
    (re.compile(r"Spawn mode for this project", re.I), "Claude Code asks which spawn mode to use"),
    (re.compile(r"\[y/N\]|\[Y/n\]|\(y/n\)", re.I), "Claude Code is asking a yes or no question"),
]
# A tool permission prompt. The Claude app should show these, but sometimes doesn't
# (a Claude Code bug), so they are also answerable from the web page.
PERMISSION = re.compile(r"Do you want to (?:proceed|make this edit|create|allow)", re.I)
# Output that means it can't run until someone signs in. Also handled from the web page.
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


def fmt_dur(sec):
    sec = int(sec)
    d, sec = divmod(sec, 86400)
    h, sec = divmod(sec, 3600)
    m, s = divmod(sec, 60)
    return (f"{d}d " if d else "") + (f"{h}h " if h or d else "") + f"{m}m {s}s"


def prepare():
    for path in (HOME, WORKDIR, LOG_DIR):
        os.makedirs(path, exist_ok=True)


def house_name():
    """The name set on the page, else RC_NAME."""
    try:
        return json.load(open(SETTINGS)).get("name") or RC_NAME
    except (OSError, ValueError, AttributeError):
        return RC_NAME


def set_house_name(name):
    with open(SETTINGS, "w") as f:
        json.dump({"name": name}, f)


def write_notes(servers):
    """Rewrite CLAUDE.md from the template, with this house's name and apps. servers: [(name, description)]."""
    try:
        text = open(TEMPLATE).read()
    except OSError:
        return
    apps = "\n".join(f"- `{n}`" + (f": {d}" if d else "") for n, d in servers) or "- none yet"
    text = text.replace("{{HOUSE}}", house_name()).replace("{{APPS}}", apps)
    with open(os.path.join(WORKDIR, "CLAUDE.md"), "w") as f:
        f.write(text)


def child_env():
    env = dict(os.environ)
    env.update(HOME=HOME, TERM="xterm-256color")
    # These turn Remote Control off, so never pass them through. APP_PASSWORD stays out of Claude's reach.
    for k in ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "CLAUDE_CODE_DISABLE_FEATURE_FLAGS",
              "DISABLE_GROWTHBOOK", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
              "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_BASE_URL", "APP_PASSWORD"):
        env.pop(k, None)
    return env


def rc_command():
    return ["claude", "remote-control", "--spawn", "same-dir", "--name", house_name()] + EXTRA_ARGS


def claude_version():
    try:
        r = subprocess.run(["claude", "--version"], env=child_env(), capture_output=True, text=True, timeout=30)
        out = (r.stdout or r.stderr).strip()
        return out.splitlines()[0] if out else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def sync_mcp(servers, log=print):
    """Register the app's MCP servers with Claude Code. servers: [(name, url, token)].
    Removes the ones it added before that are gone now."""
    env = child_env()
    try:
        old = json.load(open(MCP_STATE))
    except (OSError, ValueError):
        old = []
    for name in sorted(set(old) | {s[0] for s in servers}):
        subprocess.run(["claude", "mcp", "remove", "--scope", "user", name], env=env, cwd=WORKDIR,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    done = []
    for name, url, token in servers:
        cfg = {"type": "http", "url": url}
        if token:
            cfg["headers"] = {"Authorization": "Bearer " + token}
        r = subprocess.run(["claude", "mcp", "add-json", "--scope", "user", name, json.dumps(cfg)],
                           env=env, cwd=WORKDIR, capture_output=True, text=True, timeout=60)
        if r.returncode == 0:
            done.append(name)
        else:
            log(f"couldn't give Claude the {name} server (exit {r.returncode})")
    try:
        with open(MCP_STATE, "w") as f:
            json.dump(done, f)
    except OSError:
        pass
    log("Claude's MCP servers: " + (", ".join(done) or "none"))
    return done


# ---------------------------------------------------------------- supervisor


class Supervisor:
    def __init__(self):
        self.lock = threading.Lock()
        self.lines = deque(maxlen=400)
        self.seen = {}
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
                      local_tools=[], action="", prompt="", partial="", login_url="", claude_version="")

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
        self.set(last_output_at=now())
        # Claude Code redraws its status screen every second. Log a line only the first
        # time it shows up, until something changes the picture (a disconnect or a restart).
        key = re.sub(r"[^\w:/.?=&%-]+", " ", line).strip()
        if DISCONNECT_HINT.search(line):
            self.seen.clear()
        if key and now() - self.seen.get(key, 0) < 600:
            self.seen[key] = now()
        else:
            if len(self.seen) > 500:
                self.seen.clear()
            self.seen[key] = now()
            self.log(line)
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
        if master is None or not (self.s.get("action") in ("answer", "permission") or self.mode == "login"):
            return False
        try:
            os.write(master, text.encode())
        except OSError:
            return False
        if self.mode == "login":
            self.log("input sent to the sign-in", "supervisor")  # never log what was typed
            self.set(detail="Sent. Waiting for Claude Code.")
        else:
            self.log(f"answer sent from the web page: {'(Esc)' if text == chr(27) else text.strip()[:20] or '(Enter)'}", "supervisor")
            self.set(state="running", action="", detail="Answer sent. Waiting for Claude Code.")
        self.set(prompt="")
        return True

    def dismiss(self):
        """Forget a shown prompt, for one already answered in the Claude app."""
        if self.s.get("action") == "permission":
            self.set(state="running", action="", prompt="", detail="Remote Control process is running")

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
        self.seen.clear()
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
            if self.s.get("action") not in ("answer", "permission") and PERMISSION.search(text):
                self.log("waiting for permission: answer in the Claude app or on the web page", "supervisor")
                self.set(state="needs_setup", action="permission", detail="Claude is asking for permission.",
                         prompt="\n".join(list(recent)[-6:] + ([text.strip()] if text.strip() not in recent else [])))
                return
            if self.s.get("action") not in ("answer", "permission") and (waiting or re.search(r"[?\])]\s*$", text)):
                for pattern, reason in QUESTIONS:
                    if pattern.search(text):
                        self.log(f"waiting for an answer on the web page: {reason}", "supervisor")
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
                    self.log("paused", "supervisor")
                was_paused = True
                self.set(state="paused", detail="Paused", next_try_at=None)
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


