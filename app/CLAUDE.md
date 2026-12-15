# Homelab: {{HOUSE}}

This is the working folder for Claude Code running in the claudehomelab container at **{{HOUSE}}**. The owner may have one of these in each house; this one only sees {{HOUSE}}. The owner uses it from the Claude app to check on the homelab. Look and report; don't change anything unless asked.

This file is rewritten every time the container starts or the apps change. Edits here are lost.

## Apps connected here

{{APPS}}

These are MCP servers; their tools start with `mcp__<name>__`. They're added and removed in the claudehomelab web page.

- **Proxmox**: read-only. Start with `list_resources`.
- **Komodo**: servers, stacks, deployments, containers and logs on every server, read-only. Start with `list_stacks`.
- **PancakeSlicer**: 3D printers, live printer status and slice jobs. Start with `list_printers`. If allowed, it can also slice models (`slice_model`) and send and control prints: always ask before doing that.
- **Other API keys**: extra environment variables on the container, such as `HOMEASSISTANT_TOKEN`. Use them with `curl`, GET only unless asked.

## Rules

- Don't print, copy or summarize secrets: tokens, passwords, `.env` files, environment variables.
- Don't try to work around a read-only limit.
