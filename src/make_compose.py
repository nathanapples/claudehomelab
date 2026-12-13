"""Builds ../compose.yaml from the files in this folder, so Dockge needs only one file.
Run: python3 make_compose.py   (from the src folder)"""
import os, textwrap
here = os.path.dirname(os.path.abspath(__file__))
VERSION = open(os.path.join(here, "..", "VERSION")).read().strip()
def block(name, indent):
    text = open(os.path.join(here, name)).read()
    if name == "supervisor.py":
        assert 'VERSION = "dev"' in text
        text = text.replace('VERSION = "dev"', f'VERSION = "{VERSION}"', 1)
    text = text.replace("$", "$$")
    return textwrap.indent(text, " " * indent)

compose = f"""# Claude Code Remote Control for the homelab, version {VERSION}. Built from src/ by make_compose.py.
# Paste into a new Dockge stack (for example /opt/stacks/claude-rc) and deploy.
# Nothing here is opened to the internet: Remote Control only makes outgoing
# connections, and the status page is published only on STATUS_BIND.
name: claude-rc

services:
  claude-rc:
    build:
      context: .
      args:
        CLAUDE_CHANNEL: ${{CLAUDE_CHANNEL:-stable}}
        CLAUDE_VERSION: ${{CLAUDE_VERSION:-}}
      dockerfile_inline: |
{block("Dockerfile", 8)}
    image: claude-rc:local
    container_name: claude-rc
    hostname: ${{RC_HOSTNAME:-claude-rc}}
    init: true
    restart: unless-stopped
    # Every line in this stack's .env also reaches the container, so tokens and
    # API keys for local tools go there (Dockge's .env box).
    env_file:
      - path: .env
        required: false
    # Optional: a local DNS server that knows your internal hostnames.
    # Leave DNS_SERVER empty to use this host's normal DNS.
    dns:
      - ${{DNS_SERVER:-}}
    environment:
      PUID: ${{PUID:-1000}}
      PGID: ${{PGID:-1000}}
      TZ: ${{TZ:-America/Denver}}
      RC_NAME: ${{RC_NAME:-Homelab}}
      STATUS_TOKEN: ${{STATUS_TOKEN:-}}
      DOCKER_HOST: tcp://socket-proxy:2375
      DISABLE_AUTOUPDATER: "1"
    configs:
      - source: rc_supervisor
        target: /opt/rc/supervisor.py
      - source: rc_claude_md
        target: /opt/rc/CLAUDE.md
    volumes:
      - ${{APPS_DIR:-/apps/claude-rc}}/home:/home/claude
      - ${{APPS_DIR:-/apps/claude-rc}}/workspace:/workspace
      - ${{STACKS_DIR:-/opt/stacks}}:/workspace/stacks:ro
    ports:
      - "${{STATUS_BIND:-0.0.0.0}}:${{STATUS_PORT:-8099}}:8099"
    networks:
      - default
      - docker-proxy
    depends_on:
      socket-proxy:
        condition: service_started
        required: false
    healthcheck:
      test: ["CMD", "python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8099/healthz', timeout=5)"]
      interval: 60s
      timeout: 10s
      retries: 3
      start_period: 90s

  # Optional read-only view of this host's Docker. Off unless .env has
  # COMPOSE_PROFILES=local-docker
  socket-proxy:
    profiles: ["local-docker"]
    image: tecnativa/docker-socket-proxy:latest
    container_name: claude-rc-socket-proxy
    restart: unless-stopped
    environment:
      # Read-only: POST=0 allows only GET and HEAD.
      CONTAINERS: 1
      IMAGES: 1
      INFO: 1
      NETWORKS: 1
      VOLUMES: 1
      POST: 0
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
    networks:
      - docker-proxy

networks:
  docker-proxy:
    internal: true

configs:
  rc_supervisor:
    content: |
{block("supervisor.py", 6)}
  rc_claude_md:
    content: |
{block("CLAUDE.md", 6)}
"""
open(os.path.join(here, "..", "compose.yaml"), "w").write(compose)
print("wrote compose.yaml")
