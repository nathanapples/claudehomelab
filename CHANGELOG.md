# Changelog

## 2.0.0

- Now one image (`ghcr.io/nathanapples/claudehomelab`) with a short compose file. Settings live in `/config`; the generated compose file and `.env` slots are gone.
- Web page to add, edit, start, stop and delete MCP servers: commands run with `npx` or `uvx`, or remote MCP URLs. Shows status, logs and tools, with presets.
- Every server is at `/mcp/<name>`, protected by `APP_PASSWORD`. A Connect tab shows the Claude Code and Claude Desktop setup.
- Remote Control is a tab on the same page, and gets every enabled server automatically.
- Dozzle and other MCP servers are added from the page instead of `.env`.

## 1.1.0

- Setup no longer needs the container terminal: sign in and answer Claude Code's questions from the status page.

## 1.0.0

First release. One container that keeps Claude Code Remote Control running, with a status page.
