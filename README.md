# Claude Remote Control container (Dockge)

One container that runs Claude Code's Remote Control in your homelab, and connects it to the local tools you already run: Dozzle's MCP server for containers and logs on every VM, the Proxmox API for the VMs themselves, and up to five other local MCP servers or API keys. You turn each one on by filling in its address and token in the stack's .env. Nothing is installed on the VMs, and nothing is opened to the internet: Remote Control only makes outgoing HTTPS connections, and the status page is published only on the address you pick.

Not tested on a real host yet. The image build, the sign-in flow, the exact log lines Claude Code prints, and the real Dozzle and Proxmox connections are untested. The supervisor, the browser sign-in, the `pve` command and the MCP registration were tested against stand-ins.

## What's in the stack

- **claude-rc**: Debian with Claude Code from Anthropic's signed apt repo (stable channel), the docker CLI, and a small Python supervisor. The supervisor keeps `claude remote-control` running, restarts it with a backoff when it exits (for example after about 10 minutes without internet), and serves the status page on port 8099.
- **Local tools** from .env, set up each time the container starts. Ones left blank are skipped, and ones you blank out later are removed.
- **socket-proxy** (optional, off by default): a read-only view of this one host's Docker. Turn it on with `COMPOSE_PROFILES=local-docker` in .env. With Dozzle connected you probably don't need it.
- `/opt/stacks` is mounted read-only at `/workspace/stacks`.
- Claude's sign-in and settings live in `/apps/claude-rc/home`, so they survive rebuilds.

## Set up (once, all in the browser)

1. In Dockge, make a new stack named `claude-rc`. Paste `compose.yaml` into the compose box, and `.env.example` into the .env box. Fill in the parts you use (next sections). Set `STATUS_BIND` to this host's LAN IP, and set `STATUS_TOKEN` to a long random string, because the status page can now sign Claude in.
2. Deploy. The first build takes a few minutes.
3. Open the status page (`http://HOST:8099/?token=YOURTOKEN`). It says **Needs you** and shows a **Sign in** button. Press it.
4. Open the sign-in link it shows, sign in with your claude.ai account, and paste the code you get into the box on the status page. Press **Send code**.
5. Claude Code then asks once whether to enable Remote Control and whether to trust its work folder. Each question shows on the page with a **Yes** button. Press Yes for both.
6. The page shows **Running**, and the "Local tools" row lists what got connected.
7. Check that it shows up: ask Claude in the main chat whether this computer is connected, or open claude.ai/code and look for the session named after `RC_NAME`.

From then on it recovers by itself after network drops, reboots and container restarts. If Claude Code ever needs a new sign-in or asks something again, the page says **Needs you** and shows the same buttons. **Sign in again** is always on the page if you want to switch accounts. The container terminal still works as a fallback (`rc-setup`), but you shouldn't need it.

The page doesn't reload itself while it waits for you, so what you type isn't wiped.

When you change .env later, press Deploy in Dockge so the container is recreated with the new values. The Restart button on the status page doesn't reread .env.

## DNS for internal names

If this host already resolves your internal hostnames, leave `DNS_SERVER` empty. Otherwise set it to the IP of your local DNS server. Test from the container terminal with `getent hosts` and the name of one of your services.

## Dozzle (containers and logs on every VM)

Dozzle's MCP tools are read-only: list containers, read and search logs, stats, list hosts. On your Dozzle stack add:
```
DOZZLE_ENABLE_MCP=true
DOZZLE_MCP_TOKEN=<random string, 32+ characters>
```
Then in this stack's .env set `DOZZLE_MCP_URL` to your Dozzle address plus `/api/mcp` and `DOZZLE_MCP_TOKEN` to the same token. To make a token: `openssl rand -hex 32`.

## Proxmox (the VMs themselves)

This uses a read-only API token with Proxmox's built-in **PVEAuditor** role. It can see nodes, VMs, LXCs, storage, backups and tasks, and can't start, stop or change anything. Claude uses it through a small `pve` command, for example `pve /cluster/resources?type=vm`.

In the Proxmox web UI (Datacenter view):

1. **Permissions > Users > Add**: User name `claude`, Realm `Proxmox VE authentication server`. Give it a long random password; you won't use it.
2. **Permissions > Add > User Permission**: Path `/`, User `claude@pve`, Role `PVEAuditor`, Propagate ticked.
3. **Permissions > API Tokens > Add**: User `claude@pve`, Token ID `homelab`, leave **Privilege Separation** ticked. Copy the secret now; Proxmox shows it only once.
4. **Permissions > Add > API Token Permission**: Path `/`, API Token `claude@pve!homelab`, Role `PVEAuditor`, Propagate ticked.

Or the same from a Proxmox shell:
```
pveum user add claude@pve
pveum aclmod / -user claude@pve -role PVEAuditor
pveum user token add claude@pve homelab --privsep 1
pveum aclmod / -token 'claude@pve!homelab' -role PVEAuditor
```

Then in this stack's .env:
```
PROXMOX_URL=https://<your proxmox address>:8006
PROXMOX_TOKEN_ID=claude@pve!homelab
PROXMOX_TOKEN_SECRET=<the secret>
PROXMOX_VERIFY_TLS=false    # only if Proxmox still uses its self-signed certificate
```
With a cluster, one node's address is enough. Test from the container terminal with `pve /nodes`.

This uses the Proxmox API directly instead of a Proxmox MCP server, because the ones I found are all community projects and none is clearly maintained, and the token already limits what can be done. If you find one you like, add it as an extra MCP server below.

## Other local MCP servers (Komodo and others later)

Fill in `MCP_1_NAME`, `MCP_1_URL` and `MCP_1_TOKEN` (up to `MCP_5_...`). The server has to speak MCP over HTTP at that address. The token is sent as `Authorization: Bearer TOKEN`, or under another header if you set `MCP_1_HEADER`, such as `X-API-Key`.

- **Komodo**: there's a community MCP server (`mp-tool/komodo-mcp-server`) that runs as its own small container next to Komodo and serves MCP over HTTP. It would go in a slot here. Untested.
- **Portainer**: Portainer's own MCP server is marked as no longer supported, so I left it out.

## Other internal API keys

Any extra line in .env becomes an environment variable in the container, for example `HOMEASSISTANT_TOKEN=...`. Claude's notes tell it to use them read-only with curl against your internal addresses. Tell Claude in chat what a key is for if the name doesn't make it obvious.

## Status page

- `http://HOST:8099/` shows the state (Running, Restarting, Needs you, Paused), which local tools are connected, restart count, last exit, the newest output, and Restart and Pause buttons. It refreshes every 15 seconds.
- `/api/status` gives the same as JSON. `/healthz` returns 200 only while Remote Control is running, which is also the container's Docker healthcheck.
- With `STATUS_TOKEN` set, add `?token=YOURTOKEN` to the address. Without it, anyone who can reach the page could sign this container in to their own account or answer its questions.
- "Last session link seen" and "Last disconnect message" are guesses from Claude Code's output. The real test is whether the computer shows as connected in Claude.

Optional Home Assistant sensor (`configuration.yaml`):
```yaml
rest:
  - resource: http://HOST:8099/api/status
    scan_interval: 120
    sensor:
      - name: Claude Remote Control
        value_template: "{{ value_json.state }}"
```

## Versions and updates

This stack has numbered releases on GitHub (see Releases, and `CHANGELOG.md`). The status page shows the version you're running and the Claude Code version inside it. Twice a day it checks GitHub's newest release, and shows **update available** with a link to the release notes when there is one. Set `UPDATE_CHECK=false` in .env to turn the check off.

To update the stack: open the release, copy its `compose.yaml` into your Dockge stack, and press Deploy. Your .env, sign-in and settings stay as they are.

Claude Code itself only changes when the image is rebuilt, because the apt install doesn't update itself and `DISABLE_AUTOUPDATER=1` is set. In Dockge, rebuild the stack (or run `docker compose build --pull && docker compose up -d`). To pin a version, set `CLAUDE_VERSION` in .env. After an update, check the page once: if Claude Code asks for the one-time confirmation again, run `rc-setup`.

## Things to know

- Remote Control needs a claude.ai Pro, Max or Ultra (or Team/Enterprise) sign-in. API keys and `claude setup-token` tokens can't start it.
- Threads Claude runs here use auto mode, so Claude can run commands inside this container without asking. The tools it reaches are read-only, but it can read every token in .env (they're environment variables) and everything in `/opt/stacks`, including other stacks' .env files. Treat this container as able to see those secrets.
- MCP tokens are also saved in Claude's settings file in `/apps/claude-rc/home`.
- The container keeps a log at `/apps/claude-rc/home/rc-logs/remote-control.log` (rotates at 2 MB).
- `src/` holds readable copies of the Dockerfile, supervisor and CLAUDE.md. `src/make_compose.py` rebuilds `compose.yaml` from them and stamps in the number from `VERSION`.
