#!/bin/bash
# Compatibility entry point for installs whose /usr/local/bin/bll still runs ./manager.sh.
cd "$(dirname "$0")" || exit 1
exec bash ./scripts/manager.sh "$@"
