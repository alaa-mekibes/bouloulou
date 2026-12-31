#!/bin/bash
set -euo pipefail

# ===== Settings =====
SERVER_DIR="/root/minecraft"
BACKUP_DIR="/root/backups"
KEEP=5
LOCK="/tmp/mc_backup.lock"
OPERATION_LOCK="/run/lock/bouloulou-operation.lock"
OPERATION_HELPER="/root/bouloulou/bot/operation_lock.py"
TG_ENV="/root/bouloulou/.telegram.env"
COMPRESSION=5
WARN_MINUTES=15
# ====================

# Emergency mode: skip the warning and the waiting period
INSTANT=false
[ "${1:-}" = "--now" ] && INSTANT=true

log() { echo "[$(date '+%F %T')] $*"; }

command -v 7z > /dev/null || { echo "7z not found. Run: sudo apt install python3 p7zip-full"; exit 1; }
umask 077
if [ -z "${BOULOULOU_OPERATION_FD:-}" ]; then
    exec python3 "$OPERATION_HELPER" run backup "$0" "$@"
fi
python3 "$OPERATION_HELPER" verify "$BOULOULOU_OPERATION_FD" ||
    { echo "Unsafe operation lock; backup aborted."; exit 1; }

# CLI-only installations need no Telegram credentials. A present but invalid
# credentials file remains an error instead of silently disabling notifications.
BOT_TOKEN=""
CHAT_ID=""
if [ -f "$TG_ENV" ]; then
    credentials=$(python3 /root/bouloulou/bot/bot_config.py backup-credentials "$TG_ENV") || exit 1
    if [[ "$credentials" != *$'\n'* ]]; then
        echo "Invalid Telegram backup credentials."
        exit 1
    fi
    BOT_TOKEN=${credentials%%$'\n'*}
    CHAT_ID=${credentials#*$'\n'}
    unset credentials
fi

tg_message() {
    local response
    [ -n "$BOT_TOKEN" ] || return 0
    response=$(curl -s --max-time 30 "https://api.telegram.org/bot${BOT_TOKEN}/sendMessage" \
        -d chat_id="$CHAT_ID" \
        -d parse_mode="HTML" \
        --data-urlencode text="$1") || return 1
    grep -Eq '"ok"[[:space:]]*:[[:space:]]*true' <<< "$response"
}

# Prevent two instances from running at the same time
exec 9>"$LOCK"
flock -n 9 || { log "Backup already running, aborting."; exit 1; }

mkdir -p "$BACKUP_DIR"
SNAP_DIR="$BACKUP_DIR/.snapshot"
OUT_TMP=""
LOCAL_PUBLISHED=false
NOTIFY_FAILED=false
SERVER_WAS_RUNNING=false
START_TIME=$(date +%s)

# Runs on any exit: restores the original running state if needed
cleanup() {
    local code=$?
    local current_state=""
    if [ "$SERVER_WAS_RUNNING" = true ]; then
        if ! current_state=$(docker inspect -f '{{.State.Running}}' minecraft-server 2>/dev/null); then
            log "Could not determine server state during cleanup; check Minecraft manually."
            code=1
        elif [ "$current_state" = false ]; then
            log "Restarting server (cleanup)..."
            if ! (cd "$SERVER_DIR" && docker compose start); then
                log "Failed to restart server; check Minecraft manually."
                code=1
            fi
        elif [ "$current_state" != true ]; then
            log "Unknown server state during cleanup; check Minecraft manually."
            code=1
        fi
    fi
    rm -rf "$SNAP_DIR"
    if [ -n "$OUT_TMP" ]; then rm -rf "$OUT_TMP"; fi
    if [ "$code" -ne 0 ]; then
        if [ "$LOCAL_PUBLISHED" = true ]; then
            log "Local backup saved: $OUT_DIR/$ARCHIVE_NAME"
            [ "$NOTIFY_FAILED" = false ] || log "Telegram completion notice failed; local copy remains."
        else
            log "Local backup not created."
            tg_message "❌ <b>Minecraft local backup failed</b>"$'\n'"Host: $(hostname)"$'\n'"Time: $(date '+%F %T')"$'\n'"Exit code: $code" ||
                log "Failed to send Telegram failure notice."
        fi
    fi
    trap - EXIT
    exit "$code"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# ----- Advance warning, then wait -----
if [ "$INSTANT" = true ]; then
    log "Instant mode: skipping warning and wait."
    tg_message "🚨 <b>Emergency backup started</b>"$'\n'$'\n'"🖥 Host: $(hostname)"$'\n'"🛑 The server is being STOPPED right now." || log "Telegram warning could not be delivered."
else
    BACKUP_AT=$(date -d "+${WARN_MINUTES} minutes" '+%H:%M')
    log "Sending advance warning. Backup starts at $BACKUP_AT."
    tg_message "⚠️ <b>Minecraft backup scheduled</b>"$'\n'$'\n'"🖥 Host: $(hostname)"$'\n'"🕒 Backup starts in ${WARN_MINUTES} minutes (at ${BACKUP_AT})"$'\n'"🛑 The server will be STOPPED during the backup"$'\n'"👥 Please leave the server and save your progress." || log "Telegram warning could not be delivered."

    log "Waiting ${WARN_MINUTES} minutes..."
    sleep $(( WARN_MINUTES * 60 ))
    tg_message "🛑 <b>Backup started</b> - stopping the server now." || log "Telegram start notice could not be delivered."
fi

# Reset the timer so total time excludes the waiting period
START_TIME=$(date +%s)

# Timestamp is taken after the wait, so it matches the real backup time
DATE=$(date +%F_%H-%M)
OUT_DIR="$BACKUP_DIR/minecraft_$DATE"
OUT_TMP=""
ARCHIVE_NAME="minecraft_$DATE.7z"

if [ -e "$OUT_DIR" ]; then
    log "Backup destination already exists: $OUT_DIR"
    exit 1
fi
OUT_TMP=$(mktemp -d "$BACKUP_DIR/.minecraft_${DATE}.XXXXXX")
rm -rf "$SNAP_DIR"
mkdir -m 700 -p "$SNAP_DIR"

# ----- Stop server and take a fast snapshot -----
cd "$SERVER_DIR"
STOP_TIME=$(date +%s)
if ! INITIAL_STATE=$(docker inspect -f '{{.State.Running}}' minecraft-server 2>/dev/null); then
    log "Could not determine server state; backup aborted."
    exit 1
fi
case "$INITIAL_STATE" in
    true)
        SERVER_WAS_RUNNING=true
        log "Stopping server (waiting for world save)..."
        docker compose stop -t 120
        ;;
    false) log "Server was stopped; leaving it stopped." ;;
    *)
        log "Unknown server state: $INITIAL_STATE; backup aborted."
        exit 1
        ;;
esac

log "Copying snapshot..."
cp -a "$SERVER_DIR" "$SNAP_DIR/"

# ----- Restore original server state right away -----
if [ "$SERVER_WAS_RUNNING" = true ]; then
    log "Restarting server..."
    docker compose start || { log "Failed to restart server."; exit 1; }
    SERVER_WAS_RUNNING=false
fi
DOWNTIME=$(( $(date +%s) - STOP_TIME ))
log "Server downtime: ${DOWNTIME}s"

# ----- Compress one local archive -----
log "Creating 7z archive..."
cd "$SNAP_DIR"
7z a -t7z -mx="$COMPRESSION" -mmt=on -bso0 -bsp0 \
    "$OUT_TMP/$ARCHIVE_NAME" "$(basename "$SERVER_DIR")"
[ -s "$OUT_TMP/$ARCHIVE_NAME" ] || { log "7z did not produce an archive."; exit 1; }

# Publish the finished backup
mv "$OUT_TMP" "$OUT_DIR"
OUT_TMP=""
LOCAL_PUBLISHED=true
rm -rf "$SNAP_DIR"

SIZE=$(du -sh "$OUT_DIR" | cut -f1)
log "Created: $OUT_DIR/$ARCHIVE_NAME ($SIZE)"

# ----- Rotate new-format backups only; preserve encrypted/split archives -----
shopt -s nullglob
archive_dirs=()
for dir in "$BACKUP_DIR"/minecraft_*/; do
    [ -d "$dir" ] || continue
    archives=("$dir"/*.7z)
    [ "${#archives[@]}" -gt 0 ] && archive_dirs+=("$dir")
done
if [ "${#archive_dirs[@]}" -gt "$KEEP" ]; then
    for dir in "${archive_dirs[@]:0:${#archive_dirs[@]}-KEEP}"; do rm -rf -- "$dir"; done
fi
COUNT=${#archive_dirs[@]}
[ "$COUNT" -le "$KEEP" ] || COUNT=$KEEP

# ----- Final report -----
TOTAL=$(( $(date +%s) - START_TIME ))
DISK_FREE=$(df -h / | awk 'NR==2{print $4}')
DISK_USED=$(df -h / | awk 'NR==2{print $5}')
MODE="Scheduled"
[ "$INSTANT" = true ] && MODE="Emergency"

tg_message "✅ <b>Minecraft backup completed</b>"$'\n'$'\n'"🖥 Host: $(hostname)"$'\n'"🔖 Mode: $MODE"$'\n'"📅 Date: $(date '+%F %T')"$'\n'"📦 Local archive: $ARCHIVE_NAME"$'\n'"💾 Size: $SIZE"$'\n'"⏱ Server downtime: ${DOWNTIME}s"$'\n'"⌛ Total time: ${TOTAL}s"$'\n'"🗂 Local backups kept: $COUNT/$KEEP"$'\n'"💽 Disk free: $DISK_FREE (used $DISK_USED)" || {
    NOTIFY_FAILED=true
    exit 1
}

log "Done."
