# Changelog

Versions follow [semantic versioning](https://semver.org/). Raising the version in `app/VERSION` releases it: the build publishes the image, then tags the commit and creates a GitHub release from this file. Each release is a git tag (`v2.0.0`) and a container image tag (`ghcr.io/nathanapples/claudehomelab:2.0.0`, plus `:2.0` for the latest patch of that minor). `:latest` follows `main`.

## 2.7.1 (2026-12-24)

- Updates Claude Code. The build kept reusing an old copy (2.1.332), which was missing several fixes for being signed out while the login renews. Every build now picks up the current stable version.

## 2.7.0 (2026-12-15)

- PancakeSlicer can now slice if you allow it: tick "Allow slicing" on the connection and Claude can slice one of your projects, or a model from a link, with the printer and process you pick. Then it can print it if printing is allowed too. Tokens need the slice scope for this.

## 2.6.2 (2026-12-15)

- Permission prompts that the Claude app doesn't show (a Claude Code bug) now show on the Remote Control tab, with Allow and Deny buttons. Prompts the app does show still work there as before.

## 2.6.1 (2026-12-14)

- Claude now sees your apps: they're handed to Claude before Remote Control starts, and Remote Control restarts when you add, edit or remove one, so new sessions get them.
- Claude's notes (`CLAUDE.md`) are rewritten on every start with this house's name and its apps, so they never go stale. Edits to that file are lost.
- House name box on the Remote Control tab, for one install per house. It names the session in the Claude app and tells Claude where it is. `RC_NAME` is still the default.

## 2.6.0 (2026-12-13)

- PancakeSlicer can now print if you allow it: tick "Allow printing" on the connection and Claude can send a finished slice to a printer, and pause, resume or stop a print. It stays read-only by default.

## 2.5.0 (2026-12-13)

- Built-in read-only PancakeSlicer server: saved printers, live printer status, and slice jobs with their checks, through PancakeSlicer's own API with a read-only token.

## 2.4.0 (2026-12-13)

- Built-in read-only Komodo server: servers, stacks, deployments, containers and logs across every server Komodo manages, through Komodo's API with a read-only service user.
- Dockge support is removed (it had no API and only saw one machine). Delete any Dockge server you added. The socket proxy is no longer needed.

## 2.3.0 (2026-12-13)

- Dockge no longer needs the stacks folder. It works from a Docker socket proxy alone, so you can add one Dockge server per machine. The stacks folder is optional and only adds compose files.

## 2.2.0 (2026-12-13)

- Built-in read-only Dockge server: stacks, compose files (passwords hidden), container status and logs.
- Setup help in the Proxmox and Dockge forms.
- Presets are now just Proxmox, Dockge and Dozzle.
- The Remote Control log no longer repeats the same lines every second.

## 2.1.1 (2026-12-13)

- The Remote Control log no longer fills up with the same lines every second. Claude Code redraws its status screen constantly; now each line shows once, and again only after a disconnect or restart.

## 2.1.0 (2026-12-13)

- Built-in read-only Proxmox server. Add it from the page with your Proxmox address and a PVEAuditor API token. It only sends GET requests, and gives Claude tools for resources, nodes, VMs and containers, storage, backups, snapshots and tasks.
- The `pve` command and the `PROXMOX_*` variables are gone; use the Proxmox server instead.

## 2.0.0 (2026-12-13)

- Now one image (`ghcr.io/nathanapples/claudehomelab`) with a short compose file. Settings live in `/config`; the generated compose file and `.env` slots are gone.
- Web page to add, edit, start, stop and delete MCP servers: commands run with `npx` or `uvx`, or remote MCP URLs. Shows status, logs and tools, with presets.
- Every server is at `/mcp/<name>`, protected by `APP_PASSWORD`. A Connect tab shows the Claude Code and Claude Desktop setup.
- Remote Control is a tab on the same page, and gets every enabled server automatically.
- Dozzle and other MCP servers are added from the page instead of `.env`.

## 1.1.0

- Setup no longer needs the container terminal: sign in and answer Claude Code's questions from the status page.

## 1.0.0

First release. One container that keeps Claude Code Remote Control running, with a status page.
