# Changelog

## 1.1.0

- Setup no longer needs the container terminal. The status page has a Sign in button, shows the sign-in link, takes the code, and shows Claude Code's one-time questions with Yes and No buttons.
- Sign in again button for switching accounts.
- The page stops reloading itself while it waits for you.

## 1.0.0

First release. Not yet tested on a real host.

- One container that keeps Claude Code Remote Control running, with a status page, a Docker healthcheck, and Restart and Pause buttons.
- Optional local tools set in `.env`: Dozzle's MCP server, the Proxmox API through a read-only token (`pve` command), up to five other MCP servers over HTTP, and any extra API keys.
- Optional DNS server setting and an optional read-only view of the host's own Docker.
- The status page shows the stack version and the Claude Code version, and checks GitHub twice a day for a newer release.
