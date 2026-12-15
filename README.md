# claudehomelab

Run your local MCP servers in one container, manage them from a web page, and use them from Claude. Nothing is exposed to the internet.

- **Read-only Proxmox, built in.** Add your Proxmox address and an API token, and Claude can see nodes, VMs, containers, storage, backups and tasks.
- **Read-only Komodo, built in.** Claude can see every server, stack, deployment and container Komodo manages, with logs.
- **PancakeSlicer, built in.** Claude can see your 3D printers, their live status, and your slice jobs. Tick "Allow slicing" and it can slice a model. Tick "Allow printing" and it can also send slices to a printer and pause, resume or stop prints.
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

```

`docker compose up -d`, open `http://<host>:8099`, and add a server. The Proxmox, Komodo and PancakeSlicer forms walk you through their setup. For Remote Control, open the Remote Control tab, press **Sign in** and follow the link (needs a claude.ai Pro or Max plan).

| Variable | Default | Purpose |
|---|---|---|
| `PUID` / `PGID` / `TZ` / `UMASK` | 1000 / 1000 / Etc/UTC | Container user, group, time zone, umask |
| `APP_PASSWORD` | unset | Password for the web page, and the Bearer token for `/mcp/<name>` |
| `REMOTE_CONTROL` | true | `false` turns off Claude Remote Control |
| `RC_NAME` | Homelab | House name: the Remote Control session's name, also set on the Remote Control tab |
| `PUBLIC_URL` | the page's address | Address to show in the Connect tab, e.g. `http://192.168.1.10:8099` |

Any other variable you add (for example `HOMEASSISTANT_TOKEN`) is passed to the MCP servers and to Claude.

Everything lives in `/config`: `servers.json`, Claude's sign-in, the npm and uv caches, and `/config/files` for servers that keep files. To update: `docker compose pull && docker compose up -d`.

## Proxmox, Komodo and PancakeSlicer

All three are read-only twice over: the app only has read tools, and the account you give it can't change anything. For Proxmox that's a token with the PVEAuditor role. For Komodo it's a service user with Read and Logs permissions and an API key. For PancakeSlicer it's a token with only the read scope (or no token, if you don't use them). The forms show how to make them. PancakeSlicer is the one exception you can turn on: "Allow slicing" adds a tool for slicing models, and "Allow printing" adds two tools for sending and controlling prints.

## Security

Keep it on your LAN and set `APP_PASSWORD`. Adding a server runs a command inside the container, so anyone who can open the page can run code there. Claude in the container can read the container's environment variables, so don't put secrets there that it shouldn't see.

Proxmox, Komodo and PancakeSlicer were tested against stand-ins for their APIs, not real ones yet.
