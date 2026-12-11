#!/bin/sh
# Starts as root only to make /data writable (a bind mount like ./data:/data is
# often created by Docker as root), then runs Stockradar as PUID:PGID.
set -e

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"

if [ "$(id -u)" = "0" ]; then
    mkdir -p /data
    # some file systems (network shares) refuse chown; then just try to run
    chown -R "$PUID:$PGID" /data 2>/dev/null || echo "Warning: could not change owner of /data to $PUID:$PGID"
    exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi

exec "$@"
