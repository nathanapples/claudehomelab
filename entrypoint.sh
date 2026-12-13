#!/bin/sh
# linuxserver-style startup: run as PUID/PGID, honour TZ and UMASK.
set -e

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
CONFIG_DIR="${CONFIG_DIR:-/config}"

if [ -n "$TZ" ] && [ -f "/usr/share/zoneinfo/$TZ" ]; then
    ln -snf "/usr/share/zoneinfo/$TZ" /etc/localtime
    echo "$TZ" > /etc/timezone
fi

[ -n "$UMASK" ] && umask "$UMASK"

mkdir -p "$CONFIG_DIR/home" "$CONFIG_DIR/workspace"
export HOME="$CONFIG_DIR/home"

if [ "$(id -u)" = "0" ]; then
    echo "claudehomelab: running as uid=$PUID gid=$PGID, TZ=${TZ:-UTC}"
    # Fix ownership inside the config folder only, never inside mounted stacks.
    find "$CONFIG_DIR" -path "$CONFIG_DIR/workspace/stacks" -prune -o \( ! -user "$PUID" -o ! -group "$PGID" \) -exec chown -h "$PUID:$PGID" {} + 2>/dev/null || true
    exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups python3 /app/app/main.py
fi

exec python3 /app/app/main.py
