#!/bin/bash
# Compatibility entry point for cron jobs using the pre-reorg backup path.
cd "$(dirname "$0")" || exit 1
exec bash ./scripts/backup.sh "$@"
