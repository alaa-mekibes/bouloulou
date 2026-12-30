#!/bin/bash

# Ensure the script is run with root privileges
if [ "$EUID" -ne 0 ]; then
  echo "[-] Please run this script with root privileges (sudo)."
  exit 1
fi

umask 077
echo "[+] Starting Telegram Bot setup..."
if [ -f "/root/bouloulou/.telegram.env" ]; then
    BOT_WAS_CONFIGURED=1
else
    BOT_WAS_CONFIGURED=0
fi

# 1. Dynamic Language Selection from 'language' directory
LANG_BASE_DIR="/root/bouloulou/language"

if [ ! -d "$LANG_BASE_DIR" ]; then
    echo "[-] Error: Directory '$LANG_BASE_DIR' does not exist!"
    echo "[-] Make sure you have a 'language' folder containing language subfolders (e.g., ar, en)."
    exit 1
fi

echo "=================================================="
echo "           Bouloulou Bot Language Selection         "
echo "=================================================="

# Read available language folders dynamically
LANGS=($(find "$LANG_BASE_DIR" -mindepth 1 -maxdepth 1 -type d | xargs -n 1 basename))

if [ ${#LANGS[@]} -eq 0 ]; then
    echo "[-] Error: No language folders found inside '$LANG_BASE_DIR'!"
    exit 1
fi

for i in "${!LANGS[@]}"; do
    echo "$((i+1))) ${LANGS[$i]}"
done
echo "--------------------------------------------------"

read -p "Select language choice [1-${#LANGS[@]}]: " LANG_CHOICE

# Validate input and get selected language directory name
INDEX=$((LANG_CHOICE-1))
if [[ "$INDEX" -ge 0 && "$INDEX" -lt "${#LANGS[@]}" ]]; then
    SELECTED_LANG="${LANGS[$INDEX]}"
else
    SELECTED_LANG="${LANGS[0]}"
    echo "[i] Invalid selection, defaulting to: $SELECTED_LANG"
fi

SOURCE_LANG_DIR="$LANG_BASE_DIR/$SELECTED_LANG"
echo "[+] Selected Language: $SELECTED_LANG ($SOURCE_LANG_DIR)"

# 2. Check if responses.json and texts.json exist in the selected language folder
if [ ! -f "$SOURCE_LANG_DIR/responses.json" ] || [ ! -f "$SOURCE_LANG_DIR/texts.json" ]; then
    echo "[-] Error: Missing 'responses.json' or 'texts.json' inside '$SOURCE_LANG_DIR'!"
    exit 1
fi

# 3. Setup project directory and clean old language files
PROJECT_DIR="/root/bouloulou"
mkdir -p "$PROJECT_DIR"

# Validate and save credentials before changing language files or restarting.
# Empty prompts keep existing settings; "-" clears the optional group ID.
echo "[i] Backups and bot messages will be sent to the Telegram chat ID you provide."
if ! python3 "$PROJECT_DIR/bot/bot_config.py" configure "$PROJECT_DIR/.telegram.env"; then
    echo "[-] Telegram configuration was not saved. Bot service was not restarted."
    exit 1
fi

echo "[+] Cleaning old configuration files from $PROJECT_DIR..."
rm -f "$PROJECT_DIR/responses.json"
rm -f "$PROJECT_DIR/texts.json"

echo "[+] Copying new language files ($SELECTED_LANG) to $PROJECT_DIR..."
cp "$SOURCE_LANG_DIR/responses.json" "$PROJECT_DIR/responses.json"
cp "$SOURCE_LANG_DIR/texts.json" "$PROJECT_DIR/texts.json"

# Setup Systemd Service using your exact template configuration
BOT_SERVICE_PATH="/etc/systemd/system/bouloulou.service"

echo "[+] Configuring systemd service (bouloulou.service)..."

cat <<EOF > "$BOT_SERVICE_PATH"
[Unit]
Description=Minecraft + Telegram bot ($SELECTED_LANG)
After=network-online.target docker.service
Wants=network-online.target

[Service]
WorkingDirectory=$PROJECT_DIR
ExecStart=/usr/bin/python3 -u $PROJECT_DIR/bot/bouloulou.py
Restart=always
RestartSec=1
KillMode=process

[Install]
WantedBy=multi-user.target
EOF

read -p "Start Bouloulou bot automatically on boot? [Y/n]: " BOT_AUTOSTART
case "${BOT_AUTOSTART:-Y}" in
    [Nn]*) BOT_AUTOSTART_LABEL="disabled" ;;
    *) BOT_AUTOSTART_LABEL="enabled" ;;
esac

# Reload systemd and restart the service
systemctl daemon-reload
if [ "$BOT_AUTOSTART_LABEL" = "enabled" ]; then
    systemctl enable bouloulou.service
else
    systemctl disable bouloulou.service >/dev/null 2>&1 || true
fi
systemctl restart bouloulou.service

echo "=================================================="
echo "[✓] Bouloulou Bot ($SELECTED_LANG) installed and started successfully!"
echo "[i] Service name: bouloulou.service"
echo "[i] Working directory: $PROJECT_DIR"
echo "[i] Auto-start on boot: $BOT_AUTOSTART_LABEL"
echo "=================================================="

# 6. New installs default to daily backups; reconfiguration preserves cron.
bash "$PROJECT_DIR/scripts/backup_schedule.sh" init "$BOT_WAS_CONFIGURED" || exit 1

# 7. In-game !backup permissions (default: restricted, never silently allow everyone)
echo "=================================================="
echo "           In-Game !backup Permissions"
echo "=================================================="
echo "1) Only listed players (default; blank = nobody in-game)"
echo "2) Everyone in-game"
echo "3) Nobody in-game"
echo "--------------------------------------------------"
read -p "Who may run !backup in Minecraft? [1-3, default 1]: " BACKUP_POLICY_CHOICE
BACKUP_PLAYER_NAMES=""
case "${BACKUP_POLICY_CHOICE:-1}" in
    2) BACKUP_POLICY_ARG="everyone" ;;
    3) BACKUP_POLICY_ARG="none" ;;
    *)
        BACKUP_POLICY_ARG="players"
        read -p "Minecraft usernames allowed to run !backup (comma-separated, blank = none): " BACKUP_PLAYER_NAMES
        ;;
esac
if ! python3 "$PROJECT_DIR/bot/bot_config.py" backup-policy "$PROJECT_DIR/backup_players.json" \
    "$BACKUP_POLICY_ARG" "${BACKUP_PLAYER_NAMES:-}"; then
    echo "[-] Could not save !backup permissions."
    exit 1
fi
echo "[✓] In-game !backup permissions saved."
