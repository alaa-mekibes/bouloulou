#!/bin/bash
set -euo pipefail

SERVER_DIR="/root/minecraft"
BACKUP_DIR="/root/backups"
OPERATION_LOCK="/run/lock/bouloulou-operation.lock"
OPERATION_HELPER="/root/bouloulou/bot/operation_lock.py"

fail() { echo "[-] $*" >&2; exit 1; }
mode="interactive"
case "${1:-}" in
    --validate) mode="validate"; shift ;;
    --confirmed) mode="confirmed"; shift ;;
    --*) fail "Unknown restore mode." ;;
esac
[ "$#" -eq 1 ] || fail "Expected one backup directory."
selected="${1:-}"
name=$(basename -- "$selected")
[[ "$name" =~ ^minecraft_[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}(-[0-9]{2})?$ ]] ||
    fail "Invalid backup selection."
[ "$selected" = "$BACKUP_DIR/$name" ] && [ -d "$selected" ] && [ ! -L "$selected" ] ||
    fail "Select a backup directory directly under $BACKUP_DIR."
[ -d "$SERVER_DIR" ] || fail "Minecraft directory does not exist."
command -v 7z >/dev/null || fail "7z is required for restore (p7zip-full)."
umask 077

shopt -s nullglob
archives=("$selected"/*.7z)
legacy=("$selected"/*.7z.*)
[ "${#archives[@]}" -eq 1 ] && [ "${#legacy[@]}" -eq 0 ] ||
    fail "Restore supports only a single unencrypted .7z archive."
first="${archives[0]}"
[ -f "$first" ] && [ ! -L "$first" ] && [ -s "$first" ] ||
    fail "Empty or unsafe archive volume: $first"

if [ -z "${BOULOULOU_OPERATION_FD:-}" ]; then
    if [ "$mode" = "interactive" ]; then
        exec python3 "$OPERATION_HELPER" run restore "$0" "$@"
    fi
    exec python3 "$OPERATION_HELPER" run restore "$0" "--$mode" "$@"
fi
python3 "$OPERATION_HELPER" verify "$BOULOULOU_OPERATION_FD" ||
    fail "Unsafe operation lock."

work=$(mktemp -d "$(dirname "$SERVER_DIR")/.bouloulou-restore.XXXXXX")
original_moved=false
original_stopped=false
server_running=false
committed=false
cleanup() {
    local code=$?
    local recovered=true
    trap - EXIT
    if [ "$committed" != true ]; then
        if [ "$original_moved" = true ]; then
            [ ! -e "$SERVER_DIR" ] || mv -- "$SERVER_DIR" "$work/rejected" || code=1
            mv -- "$work/previous" "$SERVER_DIR" ||
                { echo "[-] Failed to recover old world from $work/previous" >&2; code=1; recovered=false; }
        fi
        if [ "$recovered" = true ] && [ "$original_stopped" = true ] && [ "$server_running" = true ] &&
           [ "$(docker inspect -f '{{.State.Running}}' minecraft-server 2>/dev/null)" = false ]; then
            (cd "$SERVER_DIR" && docker compose up -d) ||
                { echo "[-] Failed to restart original server; check it manually." >&2; code=1; }
        fi
    fi
    [ "$recovered" = false ] || rm -rf -- "$work"
    exit "$code"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir -m 700 "$work/extract"
7z t "$first" >/dev/null || fail "Archive test failed; old world unchanged."
7z x "$first" "-o$work/extract" -y >/dev/null ||
    fail "Archive extraction failed; old world unchanged."
[ -f "$work/extract/minecraft/docker-compose.yml" ] ||
    fail "Restored archive is missing minecraft/docker-compose.yml; old world unchanged."
if [ "$mode" = "validate" ]; then
    echo "Backup validated; old world unchanged."
    exit 0
fi
if [ "$mode" = "interactive" ]; then
    echo "[!] WARNING: Restoring will overwrite current data in $SERVER_DIR."
    read -r -p "Proceed with restoring '$name'? [y/N]: " confirm
    [[ "$confirm" =~ ^[Yy]$ ]] || { echo "Restore cancelled; old world unchanged."; exit 0; }
fi

state=$(docker inspect -f '{{.State.Running}}' minecraft-server) ||
    fail "Could not determine Minecraft state; old world unchanged."
case "$state" in
    true)
        server_running=true
        original_stopped=true
        (cd "$SERVER_DIR" && docker compose stop -t 120) ||
            fail "Could not stop Minecraft; old world unchanged."
        ;;
    false) ;;
    *) fail "Unknown Minecraft state: $state; old world unchanged." ;;
esac
mv -- "$SERVER_DIR" "$work/previous"
original_moved=true
mv -- "$work/extract/minecraft" "$SERVER_DIR"
if [ "$server_running" = true ]; then
    (cd "$SERVER_DIR" && docker compose up -d) ||
        fail "Failed to start restored server; recovering old world."
fi
committed=true
echo "[✓] Restore finished. Original Minecraft state preserved."
