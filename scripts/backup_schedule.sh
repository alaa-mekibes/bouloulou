#!/bin/bash
set -euo pipefail

BACKUP_SCRIPT="/root/bouloulou/scripts/backup.sh"
LEGACY_SCRIPT="/root/bouloulou/backup.sh"

current="$(crontab -l 2>/dev/null || true)"
managed=""
clean=""
while IFS= read -r line; do
  [ -n "$line" ] || continue
  read -r minute hour day month weekday command <<< "$line"
  if [[ "$minute" == @* ]]; then
    command="${line#"$minute"}"
    command="${command# }"
  fi
  case "$command" in
    "/bin/bash $BACKUP_SCRIPT"|"/bin/bash $BACKUP_SCRIPT "*|\
    "/bin/bash $LEGACY_SCRIPT"|"/bin/bash $LEGACY_SCRIPT "*)
      managed+="$line"$'\n' ;;
    *) clean+="$line"$'\n' ;;
  esac
done <<< "$current"
managed="${managed%$'\n'}"
clean="${clean%$'\n'}"

case "${1:-}" in
  show)
    if [ -z "$managed" ]; then
      echo "Current schedule: Disabled"
      exit 0
    fi
    label=""
    custom=false
    while IFS= read -r line; do
      [ -n "$line" ] || continue
      read -r minute hour day month weekday _ <<< "$line"
      case "$minute $hour $day $month $weekday" in
        "0 7 * * *") name="Daily at 07:00" ;;
        "0 7 * * 0") name="Weekly on Sunday at 07:00" ;;
        "0 7 1 * *") name="Monthly on day 1 at 07:00" ;;
        *) custom=true; continue ;;
      esac
      if [ -z "$label" ]; then
        label="$name"
      elif [ "$label" != "$name" ]; then
        custom=true
      fi
    done <<< "$managed"
    if [ "$custom" = true ] || [ -z "$label" ]; then
      echo "Current schedule: Custom"
      printf '%s\n' "$managed" | sed 's/^/  /'
    else
      echo "Current schedule: $label"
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

{
  if [ -n "$clean" ]; then printf '%s\n' "$clean"; fi
  if [ -n "$schedule" ]; then
    printf '%s /bin/bash %s >> /var/log/backup.log 2>&1\n' "$schedule" "$BACKUP_SCRIPT"
  fi
} | crontab -
echo "[✓] Automatic backups: $label."
