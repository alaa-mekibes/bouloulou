#!/bin/bash
set -euo pipefail

CONTAINER_NAME="minecraft-server"

if [ "$#" -ne 1 ] || [ -z "$1" ]; then
    echo "[-] Provide exactly one Minecraft command." >&2
    exit 2
fi

exec docker exec "$CONTAINER_NAME" rcon-cli "$1"
