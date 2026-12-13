# claudehomelab

Run your local MCP servers in one container, manage them from a web page, and use them from Claude. Nothing is exposed to the internet.

- **Read-only Proxmox, built in.** Add your Proxmox address and an API token, and Claude can see nodes, VMs, containers, storage, backups and tasks.
- **Read-only Dockge, built in.** Claude can see your stacks, their compose files (passwords hidden), container status and logs.
- **Any other MCP server.** Point at one already on your network, like Dozzle's, or run one with `npx` or `uvx`. Start, stop and edit them from the page, with status, logs and each server's tools.
- **One address for Claude.** Every server is at `http://<host>:8099/mcp/<name>`. The Connect tab gives you the `claude mcp add` command for Claude Code and the config for Claude Desktop.
- **Claude Remote Control built in.** Claude Code runs in the container with every enabled server already added, so you can use it from the Claude app. Sign in from the Remote Control tab.

## Install

```yaml
services:
  claudehomelab:
    image: ghcr.io/nathanapples/claudehomelab:latest
    container_name: claudehomelab
    environment:
      - PUID=1000
      - PGID=1000
      - TZ=America/Denver
      - APP_PASSWORD=change-me
    volumes:
      - /apps/claudehomelab:/config
    ports:
      - 8099:8099
    restart: unless-stopped

  # Optional, for the Dockge server: read-only view of this machine's Docker.
  socket-proxy:
    image: tecnativa/docker-socket-proxy:latest
    container_name: socket-proxy
    environment:
      - CONTAINERS=1
      - INFO=1
      - POST=0
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
    restart: unless-stopped
```

`docker compose up -d`, open `http://<host>:8099`, and add a server. The Proxmox and Dockge forms walk you through their setup. Leave out `socket-proxy` if you don't use Dockge. For Remote Control, open the Remote Control tab, press **Sign in** and follow the link (needs a claude.ai Pro or Max plan).

| Variable | Default | Purpose |
|---|---|---|
| `PUID` / `PGID` / `TZ` / `UMASK` | 1000 / 1000 / Etc/UTC | Container user, group, time zone, umask |
| `APP_PASSWORD` | unset | Password for the web page, and the Bearer token for `/mcp/<name>` |
| `REMOTE_CONTROL` | true | `false` turns off Claude Remote Control |
| `RC_NAME` | Homelab | Name the Remote Control session shows in Claude |
| `PUBLIC_URL` | the page's address | Address to show in the Connect tab, e.g. `http://192.168.1.10:8099` |

Any other variable you add (for example `HOMEASSISTANT_TOKEN`) is passed to the MCP servers and to Claude.

Everything lives in `/config`: `servers.json`, Claude's sign-in, the npm and uv caches, and `/config/files` for servers that keep files. To update: `docker compose pull && docker compose up -d`.

## Proxmox and Dockge

Both are read-only. Proxmox uses a token with the PVEAuditor role (the form shows the commands).

Dockge has no API, so the app asks Docker through a read-only socket proxy. Add one Dockge server per machine. On other machines, run just the proxy with its port open to your LAN, and use `http://<that machine>:2375`:

```yaml
services:
  socket-proxy:
    image: tecnativa/docker-socket-proxy:latest
    environment:
      - CONTAINERS=1
      - INFO=1
      - POST=0
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
    ports:
      - 2375:2375
    restart: unless-stopped
```

To let Claude read compose files too, mount that machine's stacks folder into claudehomelab read-only (like `/opt/stacks:/stacks:ro`) and set it in the form. Passwords and `.env` values are always hidden.

## Security

Keep it on your LAN and set `APP_PASSWORD`. Adding a server runs a command inside the container, so anyone who can open the page can run code there. Claude in the container can read the container's environment variables, so don't put secrets there that it shouldn't see.

Not tested on a real host yet. MCP servers, the web page and the gateway were tested outside Docker; Remote Control was tested against a stand-in for Claude Code.
