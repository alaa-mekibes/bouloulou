#!/bin/bash
set -euo pipefail

SERVER_DIR="/root/minecraft"
BACKUP_DIR="/root/backups"
KEY_FILE="/root/.config/bouloulou/backup.passphrase"

fail() { echo "[-] $*" >&2; exit 1; }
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
encrypted=("$selected"/*.7z.[0-9][0-9][0-9].gpg)
plaintext=("$selected"/*.7z.[0-9][0-9][0-9])
if [ "${#encrypted[@]}" -gt 0 ]; then
    [ "${#plaintext[@]}" -eq 0 ] || fail "Mixed encrypted and unencrypted archive parts."
    command -v gpg >/dev/null || fail "gpg is required to decrypt this backup."
    [ -s "$KEY_FILE" ] && [ ! -L "$KEY_FILE" ] &&
        [ "$(stat -c %a "$KEY_FILE" 2>/dev/null)" = 600 ] &&
        [ "$(stat -c %u "$KEY_FILE" 2>/dev/null)" = "$(id -u)" ] &&
        [ "$(stat -c %a "$(dirname "$KEY_FILE")" 2>/dev/null)" = 700 ] ||
        fail "Missing or insecure encryption key: $KEY_FILE"
    parts=("${encrypted[@]}")
    base=$(basename "${parts[0]}")
    base="${base%.gpg}"
else
    [ "${#plaintext[@]}" -gt 0 ] || fail "No archive volumes found."
    echo "[!] WARNING: This historical backup is unencrypted; its server.properties may contain passwords."
    parts=("${plaintext[@]}")
    base=$(basename "${parts[0]}")
fi
[[ "$base" == *.7z.001 ]] || fail "First archive volume (.7z.001) is missing."
base="${base%.001}"
suffix=""
[ "${#encrypted[@]}" -eq 0 ] || suffix=".gpg"
for i in "${!parts[@]}"; do
    expected=$(printf '%s.%03d' "$base" "$((i + 1))")
    [ "$(basename "${parts[i]}")" = "$expected$suffix" ] ||
        fail "Missing or unexpected archive volume: $expected"
    [ -f "${parts[i]}" ] && [ ! -L "${parts[i]}" ] && [ -s "${parts[i]}" ] ||
        fail "Empty or unsafe archive volume: ${parts[i]}"
done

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
mkdir -m 700 "$work/volumes" "$work/extract"
if [ "${#encrypted[@]}" -gt 0 ]; then
    for part in "${parts[@]}"; do
        gpg --batch --yes --pinentry-mode loopback --no-symkey-cache \
            --passphrase-file "$KEY_FILE" --output "$work/volumes/$(basename "${part%.gpg}")" \
            --decrypt "$part" || fail "Decryption failed: $(basename "$part"). Old world unchanged."
    done
    first="$work/volumes/$base.001"
else
    for part in "${parts[@]}"; do
        cp -- "$part" "$work/volumes/"
    done
    first="$work/volumes/$base.001"
fi
7z t "$first" >/dev/null || fail "Archive test failed; old world unchanged."
7z x "$first" "-o$work/extract" -y >/dev/null ||
    fail "Archive extraction failed; old world unchanged."
[ -f "$work/extract/minecraft/docker-compose.yml" ] ||
    fail "Restored archive is missing minecraft/docker-compose.yml; old world unchanged."
echo "[!] WARNING: Restoring will overwrite current data in $SERVER_DIR."
read -r -p "Proceed with restoring '$name'? [y/N]: " confirm
[[ "$confirm" =~ ^[Yy]$ ]] || { echo "Restore cancelled; old world unchanged."; exit 0; }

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
