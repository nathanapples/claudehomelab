# Homelab

This is the working folder for Claude Code running in the claudehomelab container. The owner uses it from the Claude app to check on the homelab. Look and report; don't change anything unless asked.

## What you can reach

- **MCP servers**: `claude mcp list` shows them. They're added and removed in the claudehomelab web page.
- **Proxmox** (`pve` command, only if `PROXMOX_*` is set): read-only API. For example `pve /cluster/resources?type=vm`, `pve /nodes`, `pve /cluster/tasks`.
- **Other API keys**: extra environment variables on the container, such as `HOMEASSISTANT_TOKEN`. Use them with `curl`, GET only unless asked.
- `./stacks`, if mounted, holds the host's compose stacks, read-only.

## Rules

- Don't print, copy or summarize secrets: tokens, passwords, `.env` files, environment variables.
- Don't try to work around a read-only limit.
