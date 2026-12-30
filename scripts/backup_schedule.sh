#!/bin/bash
set -euo pipefail

BACKUP_SCRIPT="/root/bouloulou/scripts/backup.sh"
LEGACY_SCRIPT="/root/bouloulou/backup.sh"

current="$(crontab -l 2>/dev/null || true)"
managed="$(printf '%s\n' "$current" | grep -F -e "$BACKUP_SCRIPT" -e "$LEGACY_SCRIPT" || true)"

case "${1:-}" in
  show)
    if [ -n "$managed" ]; then
      printf 'Current backup schedule:\n%s\n' "$managed"
    else
      echo "Automatic backups are disabled."
    fi
    exit 0
    ;;
  init)
    if [ "${2:-}" != 0 ] || [ -n "$managed" ]; then
      echo "[i] Existing backup schedule preserved."
      exit 0
    fi
    choice=1
    ;;
  set)
    choice="${2:-}"
    ;;
  *)
    echo "Usage: backup_schedule.sh {show|init 0|init 1|set 1..4}" >&2
    exit 2
    ;;
esac

case "$choice" in
  1) schedule="0 7 * * *"; label="daily at 07:00" ;;
  2) schedule="0 7 * * 0"; label="weekly on Sunday at 07:00" ;;
  3) schedule="0 7 1 * *"; label="monthly on day 1 at 07:00" ;;
  4) schedule=""; label="disabled" ;;
  *) echo "[-] Invalid backup schedule selection." >&2; exit 2 ;;
esac

if [ -n "$schedule" ] && [ ! -f "$BACKUP_SCRIPT" ]; then
  echo "[-] Backup script not found: $BACKUP_SCRIPT" >&2
  exit 1
fi

clean="$(printf '%s\n' "$current" | grep -Fv -e "$BACKUP_SCRIPT" -e "$LEGACY_SCRIPT" || true)"
{
  if [ -n "$clean" ]; then printf '%s\n' "$clean"; fi
  if [ -n "$schedule" ]; then
    printf '%s /bin/bash %s >> /var/log/backup.log 2>&1\n' "$schedule" "$BACKUP_SCRIPT"
  fi
} | crontab -
echo "[✓] Automatic backups: $label."
