# claudehomelab

Run your local MCP servers in one container, manage them from a web page, and use them from Claude. Nothing is exposed to the internet.

- **MCP servers from a web page.** Add, edit, start, stop and delete servers. Run anything with `npx` or `uvx` (presets for fetch, time, memory, files, git and more), or point at an MCP server that already runs on your network, like Dozzle's. See status, logs and each server's tools.
- **Read-only Proxmox, built in.** Add your Proxmox address and an API token, and Claude can see nodes, VMs, containers, storage, backups and tasks. It only ever reads, and isn't a third-party server.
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
      # - /opt/stacks:/config/workspace/stacks:ro   # lets Claude read your compose stacks
    ports:
      - 8099:8099
    restart: unless-stopped
```

`docker compose up -d`, open `http://<host>:8099`, and add a server. For Remote Control, open the Remote Control tab, press **Sign in** and follow the link (needs a claude.ai Pro or Max plan).

| Variable | Default | Purpose |
|---|---|---|
| `PUID` / `PGID` / `TZ` / `UMASK` | 1000 / 1000 / Etc/UTC | Container user, group, time zone, umask |
| `APP_PASSWORD` | unset | Password for the web page, and the Bearer token for `/mcp/<name>` |
| `REMOTE_CONTROL` | true | `false` turns off Claude Remote Control |
| `RC_NAME` | Homelab | Name the Remote Control session shows in Claude |
| `PUBLIC_URL` | the page's address | Address to show in the Connect tab, e.g. `http://192.168.1.10:8099` |

Any other variable you add (for example `HOMEASSISTANT_TOKEN`) is passed to the MCP servers and to Claude.

Everything lives in `/config`: `servers.json`, Claude's sign-in, the npm and uv caches, and `/config/files` for servers that keep files. To update: `docker compose pull && docker compose up -d`.

## Proxmox

Make a token that can only look, then add a server of type **Proxmox, read-only** with the address (like `https://192.168.1.5:8006`), the token ID and the secret. From a Proxmox shell:

```
pveum user add claude@pve
pveum aclmod / -user claude@pve -role PVEAuditor
pveum user token add claude@pve homelab --privsep 1
pveum aclmod / -token 'claude@pve!homelab' -role PVEAuditor
```

Copy the secret it prints; Proxmox shows it only once. The built-in server only sends GET requests, and the PVEAuditor role means Proxmox would refuse a change anyway.

## Security

Keep it on your LAN and set `APP_PASSWORD`. Adding a server runs a command inside the container, so anyone who can open the page can run code there. Claude in the container can read the container's environment variables, so don't put secrets there that it shouldn't see.

Not tested on a real host yet. MCP servers, the web page and the gateway were tested outside Docker; Remote Control was tested against a stand-in for Claude Code.
