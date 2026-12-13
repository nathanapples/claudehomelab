# Homelab

This is the working folder for Claude Code running in the claudehomelab container. The owner uses it from the Claude app to check on the homelab. Look and report; don't change anything unless asked.

## What you can reach

- **MCP servers**: `claude mcp list` shows them. They're added and removed in the claudehomelab web page.
- **Proxmox** (MCP server, if added): read-only. Start with `list_resources`; the token can't change anything.
- **Other API keys**: extra environment variables on the container, such as `HOMEASSISTANT_TOKEN`. Use them with `curl`, GET only unless asked.
- **Komodo** (MCP server, if added): servers, stacks, deployments, containers and logs on every server, read-only.
- **PancakeSlicer** (MCP server, if added): 3D printers, live printer status and slice jobs. If printing is allowed it can also send and control prints: always ask before doing that.

## Rules

- Don't print, copy or summarize secrets: tokens, passwords, `.env` files, environment variables.
- Don't try to work around a read-only limit.
