#!/bin/bash
# Compatibility entry point for the pre-reorg updater path.
cd "$(dirname "$0")" || exit 1
exec bash ./scripts/update.sh "$@"
