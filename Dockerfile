FROM debian:trixie-slim

# Changes when a new stable Claude Code is out, so the build doesn't reuse a cached older one.
ARG CLAUDE_CODE_STABLE=

# python3: the app. nodejs/npm and uv: run MCP servers with npx and uvx. git: for git-based servers.
RUN echo "Claude Code stable: ${CLAUDE_CODE_STABLE:-unknown}" \
    && apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl gnupg python3 python3-venv nodejs npm git jq less procps tzdata \
    && install -d -m 0755 /etc/apt/keyrings \
    && curl -fsSL https://downloads.claude.ai/keys/claude-code.asc -o /etc/apt/keyrings/claude-code.asc \
    && gpg --show-keys --with-colons /etc/apt/keyrings/claude-code.asc | grep -q '31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE' \
    && echo "deb [signed-by=/etc/apt/keyrings/claude-code.asc] https://downloads.claude.ai/claude-code/apt/stable stable main" > /etc/apt/sources.list.d/claude-code.list \
    && apt-get update && apt-get install -y --no-install-recommends claude-code \
    && claude --version \
    && rm -rf /var/lib/apt/lists/* /root/.gnupg

# uv gives uvx for Python MCP servers. mcp-proxy turns a command-line MCP server into an HTTP one.
RUN python3 -m venv /opt/tools \
    && /opt/tools/bin/pip install --no-cache-dir uv mcp-proxy==0.15.2 \
    && ln -s /opt/tools/bin/uv /opt/tools/bin/uvx /opt/tools/bin/mcp-proxy /usr/local/bin/

WORKDIR /app
COPY app/ ./app/
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

ENV CONFIG_DIR=/config \
    PORT=8099 \
    PUID=1000 \
    PGID=1000 \
    TZ=Etc/UTC \
    DISABLE_AUTOUPDATER=1 \
    PYTHONUNBUFFERED=1
VOLUME ["/config"]
EXPOSE 8099
HEALTHCHECK --interval=60s --timeout=10s --start-period=30s \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8099/healthz', timeout=5)"
ENTRYPOINT ["/entrypoint.sh"]
