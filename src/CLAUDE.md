# Homelab observer

This folder is the working folder for Claude Code running in the `claude-rc` container. Its owner uses it from the Claude app to check on the homelab. Look and report; don't change anything.

## What you can reach

Check what's turned on before you use it: `claude mcp list` shows the local MCP servers, and the status page lists them too. Anything not set in this stack's `.env` is simply missing.

- **Dozzle (MCP server `dozzle`)**: containers, logs, log search and stats across every Docker host Dozzle watches. Start here for anything about containers on the VMs.
- **Proxmox (`pve` command)**: read-only Proxmox API with a PVEAuditor token. Examples:
  - `pve /cluster/resources?type=vm` lists every VM and LXC with status, CPU, memory and disk.
  - `pve /nodes` lists the Proxmox nodes and their load.
  - `pve /nodes/NODE/qemu/VMID/status/current` shows one VM.
  - `pve /cluster/tasks` shows recent tasks such as backups, and whether they failed.
  - `pve /nodes/NODE/storage` shows storage use.
  - The token can't start, stop or change anything, so don't try.
- **Other local MCP servers** (`MCP_1_...` to `MCP_5_...` in `.env`): each shows up in `claude mcp list` under the name given there.
- **Other internal API keys**: any extra line in this stack's `.env` is an environment variable here, for example `HOMEASSISTANT_TOKEN`. Use them with `curl` against the matching internal address, read-only (GET) unless the owner asks for more.
- **This host's Docker** (only if the local-docker option is on): `docker` goes through a read-only socket proxy. If `docker ps` can't connect, that option is off; use Dozzle instead.
- `./stacks` is this host's `/opt/stacks`, read-only. Each folder is a compose stack.

## Rules

- Don't print, copy or summarize secrets: tokens and passwords in `.env` files, environment variables, container settings or API answers.
- Don't try to work around a read-only limit.
