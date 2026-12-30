#!/bin/bash
set -euo pipefail

# ===== Settings =====
SERVER_DIR="/root/minecraft"
BACKUP_DIR="/root/backups"
KEEP=5
LOCK="/tmp/mc_backup.lock"
TG_ENV="/root/bouloulou/.telegram.env"
KEY_FILE="/root/.config/bouloulou/backup.passphrase"
VOLUME_SIZE="45m"
COMPRESSION=5
WARN_MINUTES=15
# ====================

# Emergency mode: skip the warning and the waiting period
INSTANT=false
[ "${1:-}" = "--now" ] && INSTANT=true

log() { echo "[$(date '+%F %T')] $*"; }

command -v 7z > /dev/null || { echo "7z not found. Run: sudo apt install python3 p7zip-full gnupg"; exit 1; }
command -v gpg > /dev/null || { echo "gpg not found. Run: sudo apt install python3 p7zip-full gnupg"; exit 1; }
if [ ! -s "$KEY_FILE" ] || [ -L "$KEY_FILE" ] ||
   [ "$(stat -c %a "$KEY_FILE" 2>/dev/null)" != 600 ] ||
   [ "$(stat -c %u "$KEY_FILE" 2>/dev/null)" != "$(id -u)" ] ||
   [ "$(stat -c %a "$(dirname "$KEY_FILE")" 2>/dev/null)" != 700 ]; then
    echo "Missing or insecure encryption key at $KEY_FILE. Run Bouloulou bot setup first."
    exit 1
fi
umask 077

# Read only the upload credentials; never execute environment file contents.
credentials=$(python3 /root/bouloulou/bot/bot_config.py backup-credentials "$TG_ENV") || exit 1
if [[ "$credentials" != *$'\n'* ]]; then
    echo "Invalid Telegram backup credentials."
    exit 1
fi
BOT_TOKEN=${credentials%%$'\n'*}
CHAT_ID=${credentials#*$'\n'}
unset credentials

tg_message() {
    local response
    response=$(curl -s --max-time 30 "https://api.telegram.org/bot${BOT_TOKEN}/sendMessage" \
        -d chat_id="$CHAT_ID" \
        -d parse_mode="HTML" \
        --data-urlencode text="$1") || return 1
    grep -Eq '"ok"[[:space:]]*:[[:space:]]*true' <<< "$response"
}

tg_file() {
    local file="$1" caption="$2" response
    response=$(curl -s --max-time 900 \
        -F chat_id="$CHAT_ID" \
        -F document=@"$file" \
        -F caption="$caption" \
        "https://api.telegram.org/bot${BOT_TOKEN}/sendDocument") || return 1
    grep -Eq '"ok"[[:space:]]*:[[:space:]]*true' <<< "$response"
}

# Prevent two instances from running at the same time
exec 9>"$LOCK"
flock -n 9 || { log "Backup already running, aborting."; exit 1; }

mkdir -p "$BACKUP_DIR"
SNAP_DIR="$BACKUP_DIR/.snapshot"
OUT_TMP=""
LOCAL_PUBLISHED=false
UPLOAD_FAILED_PART=""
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
            log "Local backup saved: $OUT_DIR"
            if [ -n "$UPLOAD_FAILED_PART" ]; then
                log "Telegram delivery failed for part: $UPLOAD_FAILED_PART"
                tg_message "⚠️ Local backup saved: $OUT_DIR. Telegram delivery failed for part: $UPLOAD_FAILED_PART" ||
                    log "Failed to send Telegram failure notice."
            else
                log "Post-backup step failed; local copy remains."
            fi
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

# ----- Compress snapshot into multi-volume 7z -----
log "Creating multi-volume 7z archive..."
cd "$SNAP_DIR"
7z a -t7z -v"$VOLUME_SIZE" -mx="$COMPRESSION" -mmt=on -bso0 -bsp0 \
    "$OUT_TMP/$ARCHIVE_NAME" "$(basename "$SERVER_DIR")"

shopt -s nullglob
volumes=("$OUT_TMP/$ARCHIVE_NAME".[0-9][0-9][0-9])
if [ "${#volumes[@]}" -eq 0 ]; then
    log "7z did not produce archive volumes."
    exit 1
fi
for part in "${volumes[@]}"; do
    gpg --batch --yes --pinentry-mode loopback --no-symkey-cache \
        --cipher-algo AES256 --passphrase-file "$KEY_FILE" \
        --output "$part.gpg" --symmetric "$part"
    rm -f -- "$part"
done

# Publish the finished backup
mv "$OUT_TMP" "$OUT_DIR"
OUT_TMP=""
LOCAL_PUBLISHED=true
rm -rf "$SNAP_DIR"

PARTS=$(ls -1 "$OUT_DIR" | wc -l)
SIZE=$(du -sh "$OUT_DIR" | cut -f1)
log "Created: $OUT_DIR ($SIZE, $PARTS parts)"

# ----- Rotate only encrypted backups; leave historical plaintext untouched -----
encrypted_dirs=()
for dir in "$BACKUP_DIR"/minecraft_*/; do
    [ -d "$dir" ] || continue
    encrypted_parts=("$dir"/*.7z.001.gpg)
    [ "${#encrypted_parts[@]}" -gt 0 ] && encrypted_dirs+=("$dir")
done
if [ "${#encrypted_dirs[@]}" -gt "$KEEP" ]; then
    for dir in "${encrypted_dirs[@]:0:${#encrypted_dirs[@]}-KEEP}"; do rm -rf -- "$dir"; done
fi
COUNT=${#encrypted_dirs[@]}
[ "$COUNT" -le "$KEEP" ] || COUNT=$KEEP

# ----- Upload to Telegram -----
log "Uploading to Telegram..."
INDEX=0
for part in "$OUT_DIR"/*; do
    INDEX=$((INDEX + 1))
    log "Uploading part $INDEX/$PARTS..."
    tg_file "$part" "Backup $DATE - part $INDEX/$PARTS" || {
        UPLOAD_FAILED_PART=$(basename "$part")
        exit 1
    }
done

# ----- Final report -----
TOTAL=$(( $(date +%s) - START_TIME ))
DISK_FREE=$(df -h / | awk 'NR==2{print $4}')
DISK_USED=$(df -h / | awk 'NR==2{print $5}')
MODE="Scheduled"
[ "$INSTANT" = true ] && MODE="Emergency"

tg_message "✅ <b>Minecraft backup completed</b>"$'\n'$'\n'"🖥 Host: $(hostname)"$'\n'"🔖 Mode: $MODE"$'\n'"📅 Date: $(date '+%F %T')"$'\n'"📦 Archive: $ARCHIVE_NAME.001.gpg ..."$'\n'"💾 Size: $SIZE"$'\n'"🧩 Telegram parts: $PARTS"$'\n'"⏱ Server downtime: ${DOWNTIME}s"$'\n'"⌛ Total time: ${TOTAL}s"$'\n'"🗂 Local backups kept: $COUNT/$KEEP"$'\n'"💽 Disk free: $DISK_FREE (used $DISK_USED)" || log "Telegram completion notice could not be delivered; local backup remains at $OUT_DIR."

log "Done."
