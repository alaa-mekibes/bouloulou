#!/bin/bash

# Ensure the script is run with root privileges
if [ "$EUID" -ne 0 ]; then
  echo "[-] Please run this script with root privileges (sudo)."
  exit 1
fi

# Force working directory to the Bouloulou install root
cd "$(dirname "$0")/.."
BOT_DIR="$PWD"
SCRIPTS_DIR="$BOT_DIR/scripts"
BOT_CODE_DIR="$BOT_DIR/bot"

# CHMOD all scripts to be executable safely using absolute paths
chmod +x "$SCRIPTS_DIR/setup_server.sh" 2>/dev/null
chmod +x "$SCRIPTS_DIR/backup.sh" 2>/dev/null
chmod +x "$SCRIPTS_DIR/setup_bot.sh" 2>/dev/null
chmod +x "$SCRIPTS_DIR/restart_bot.sh" 2>/dev/null
chmod +x "$SCRIPTS_DIR/remove_bot.sh" 2>/dev/null
chmod +x "$SCRIPTS_DIR/command.sh" 2>/dev/null
chmod +x "$SCRIPTS_DIR/rcon.sh" 2>/dev/null
chmod +x "$SCRIPTS_DIR/setup_docker.sh" 2>/dev/null
chmod +x "$SCRIPTS_DIR/update.sh" 2>/dev/null

MC_DIR="/root/minecraft"
BACKUP_DIR="/root/backups"
CONTAINER_NAME="minecraft-server"
BOT_SERVICE="bouloulou.service"
VERSION_FILE="$BOT_DIR/VERSION"
BACKUP_PLAYERS_FILE="$BOT_DIR/backup_players.json"
FAKE_PLAYERS_FILE="$BOT_DIR/fake_players.json"
IDLE_PAUSE_NOTICE=""
if [ -f "$MC_DIR/data/server.properties" ]; then
    IDLE_PAUSE_NOTICE="$(python3 "$BOT_CODE_DIR/server_settings.py" \
        "$MC_DIR/data/server.properties")" || echo "[-] Could not update Minecraft idle setting."
fi

# Pause utility to return home safely
pause() {
    echo ""
    read -p "Press [Enter] to return to the Home menu..."
}

# Dynamic System Status Checks
check_mc_installed() {
    [ -f "$MC_DIR/docker-compose.yml" ]
}

check_mc_running() {
    docker ps --format '{{.Names}}' 2>/dev/null | grep -q "^${CONTAINER_NAME}$"
}

server_state() {
    python3 "$BOT_CODE_DIR/server_ops.py" server.status | python3 -c '
import json, sys
try:
    response = json.load(sys.stdin)
    if type(response["ok"]) is not bool:
        raise ValueError("Invalid status response")
    if not response["ok"]:
        print("[-] " + response["error"]["message"], file=sys.stderr)
        print("unavailable")
    else:
        installed = response["result"]["installed"]
        running = response["result"]["running"]
        if type(installed) is not bool or type(running) is not bool:
            raise ValueError("Invalid status result")
        if not installed and running:
            raise ValueError("Invalid status result")
        print("absent" if not installed else "running" if running else "stopped")
except (ValueError, KeyError, TypeError):
    print("[-] Could not read Minecraft status.", file=sys.stderr)
    print("unavailable")
'
}

server_operation() {
    python3 "$BOT_CODE_DIR/server_ops.py" "$@" | python3 -c '
import json, sys
try:
    response = json.load(sys.stdin)
    if type(response["ok"]) is not bool:
        raise ValueError("Invalid operation response")
    if not response["ok"]:
        print("[-] " + response["error"]["message"])
        sys.exit(1)
    if sys.argv[1] == "server.logs_recent":
        lines = response["result"]["lines"]
        if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
            raise ValueError("Invalid log result")
        print("\n".join(lines))
    else:
        label = {"server.start": "started", "server.stop": "stopped",
                 "server.restart": "restarted"}[sys.argv[1]]
        running = response["result"]["running"]
        if type(running) is not bool or running != (sys.argv[1] != "server.stop"):
            raise ValueError("Invalid power result")
        print("[✓] Server " + label + ".")
except (ValueError, KeyError, TypeError):
    print("[-] Could not read Minecraft operation result.")
    sys.exit(1)
' "$1"
}

check_bot_installed() {
    systemctl list-unit-files "${BOT_SERVICE}" 2>/dev/null | grep -q "${BOT_SERVICE}"
}

check_bot_running() {
    systemctl is-active --quiet "${BOT_SERVICE}" 2>/dev/null
}

# Manage In-Game Backup Players (backup_players.json)
manage_backup_players() {
    if [ ! -f "$BACKUP_PLAYERS_FILE" ]; then
        mkdir -p "$BOT_DIR"
        python3 "$BOT_CODE_DIR/bot_config.py" backup-policy "$BACKUP_PLAYERS_FILE" none || return
    fi
    while true; do
        clear
        echo "=================================================="
        echo "           In-Game Backup Admins Manager          "
        echo "=================================================="
        echo "Current !backup policy:"
        echo "--------------------------------------------------"
        python3 "$BOT_CODE_DIR/bot_config.py" backup-policy-show "$BACKUP_PLAYERS_FILE" || {
            echo "[-] Fix backup_players.json before editing."
            pause
            return
        }
        echo "--------------------------------------------------"
        echo "1) Add a Player"
        echo "2) Remove a Player"
        echo "3) Set everyone / nobody"
        echo "4) Back to Main Menu"
        echo "--------------------------------------------------"
        read -p "Select choice [1-4]: " BP_CHOICE
        case $BP_CHOICE in
            1)
                read -p "Enter Minecraft username to ADD: " NEW_PLAYER
                [ -n "$NEW_PLAYER" ] && python3 "$BOT_CODE_DIR/bot_config.py" backup-player-add "$BACKUP_PLAYERS_FILE" "$NEW_PLAYER"
                pause
                ;;
            2)
                read -p "Enter Minecraft username to REMOVE: " REM_PLAYER
                [ -n "$REM_PLAYER" ] && python3 "$BOT_CODE_DIR/bot_config.py" backup-player-remove "$BACKUP_PLAYERS_FILE" "$REM_PLAYER"
                pause
                ;;
            3)
                echo "1) Everyone in-game"
                echo "2) Nobody in-game (console/Telegram still work)"
                read -p "Select choice [1-2]: " BP_MODE
                case "$BP_MODE" in
                    1) python3 "$BOT_CODE_DIR/bot_config.py" backup-policy "$BACKUP_PLAYERS_FILE" everyone ;;
                    2) python3 "$BOT_CODE_DIR/bot_config.py" backup-policy "$BACKUP_PLAYERS_FILE" none ;;
                esac
                pause
                ;;
            4|*) break ;;
        esac
    done
}

manage_fake_players() {
    local choice kind action value
    while true; do
        clear
        echo "=================================================="
        echo "             Fake Player Rules                    "
        echo "=================================================="
        python3 "$BOT_CODE_DIR/fake_players.py" list "$FAKE_PLAYERS_FILE" || {
            echo "Fix the JSON file before editing rules."
            pause
            return
        }
        echo "--------------------------------------------------"
        echo " 1) Add rule"
        echo " 2) Remove rule"
        echo " 3) Back to Main Menu"
        read -r -p "Select choice [1-3]: " choice
        case "$choice" in
            1) action="add" ;;
            2) action="remove" ;;
            3) return ;;
            *) continue ;;
        esac
        echo " 1) Exact name"
        echo " 2) Prefix"
        echo " 3) Suffix"
        echo " 4) Regex pattern"
        read -r -p "Select rule kind [1-4]: " choice
        case "$choice" in
            1) kind="names" ;;
            2) kind="prefixes" ;;
            3) kind="suffixes" ;;
            4) kind="patterns" ;;
            *) echo "[-] Invalid rule kind"; pause; continue ;;
        esac
        read -r -p "Enter rule: " value
        printf '%s\n' "$value" | python3 "$BOT_CODE_DIR/fake_players.py" "$action" "$FAKE_PLAYERS_FILE" "$kind"
        echo "Rules reload automatically in the bot within a few seconds."
        echo "The in-game !backup allowlist is separate."
        pause
    done
}

# 1. Dynamic Server Control
server_status() {
    local state
    while true; do
        clear
        echo "=================================================="
        echo "               Server Status & Control            "
        echo "=================================================="

        state="$(server_state)"
        if [ "$state" = "unavailable" ]; then
            pause
            break
        fi
        if [ "$state" = "absent" ]; then
            echo "[Status] Minecraft Server is NOT INSTALLED."
            echo "--------------------------------------------------"
            echo "1) Install Minecraft Server Now (setup_server.sh)"
            echo "2) Back to Main Menu"
            echo "--------------------------------------------------"
            read -p "Select choice [1-2]: " CHOICE
            case $CHOICE in
                1) 
                    if [ -f "$SCRIPTS_DIR/setup_server.sh" ]; then
                        "$SCRIPTS_DIR/setup_server.sh"
                    else
                        echo "[-] setup_server.sh not found!"
                    fi
                    pause 
                    ;;
                2|*) break ;;
            esac
            continue
        fi

        if [ "$state" = "running" ]; then
            echo "[Status] Minecraft Server is RUNNING."
            echo "--------------------------------------------------"
            echo "1) View Live Logs (Press Ctrl+C inside logs to return)"
            echo "2) Stop Server (docker compose down)"
            echo "3) Restart Server"
            echo "4) Back to Main Menu"
            echo "--------------------------------------------------"
            read -p "Select choice [1-4]: " CHOICE
            case $CHOICE in
                1) 
                    docker logs -f "$CONTAINER_NAME"
                    pause
                    ;;
                2) server_operation server.stop ; pause ;;
                3) server_operation server.restart ; pause ;;
                4|*) break ;;
            esac
        else
            echo "[Status] Minecraft Server is STOPPED."
            echo "--------------------------------------------------"
            echo "1) Start Server (docker compose up -d)"
            echo "2) View Last Logs"
            echo "3) Back to Main Menu"
            echo "--------------------------------------------------"
            read -p "Select choice [1-3]: " CHOICE
            case $CHOICE in
                1) server_operation server.start ; pause ;;
                2) server_operation server.logs_recent 100 ; pause ;;
                3|*) break ;;
            esac
        fi
    done
}

# 2. Backup Manager & Restore
backup_manager() {
    while true; do
        clear
        echo "=================================================="
        echo "               Backup Manager & Restore           "
        echo "=================================================="
        echo "1) Take Manual Backup Now (backup.sh)"
        echo "2) Browse & Restore Previous Backup from /root/backups"
        echo "3) Automatic Backup Schedule"
        echo "4) Delete a Supported Local Backup"
        echo "5) Back to Main Menu"
        echo "--------------------------------------------------"
        read -p "Select choice [1-5]: " BKP_CHOICE

        case $BKP_CHOICE in
            1)
                if [ -f "$SCRIPTS_DIR/backup.sh" ]; then
                    echo "[+] Running backup script..."
                    "$SCRIPTS_DIR/backup.sh" --now
                else
                    echo "[-] backup.sh not found!"
                fi
                pause
                ;;
            2)
                if [ ! -d "$BACKUP_DIR" ]; then
                    echo "[-] No backup directories found in $BACKUP_DIR."
                    pause
                    continue
                fi

                echo "Available Backups:"
                echo "--------------------------------------------------"
                BACKUPS=()
                for backup in "$BACKUP_DIR"/minecraft_*/; do
                    [ -d "$backup" ] && [ ! -L "${backup%/}" ] || continue
                    BACKUPS+=("$(basename "${backup%/}")")
                done
                if [ ${#BACKUPS[@]} -eq 0 ]; then
                    echo "[-] No valid backup folders found."
                    pause
                    continue
                fi

                for i in "${!BACKUPS[@]}"; do
                    echo "$((i+1))) ${BACKUPS[$i]}"
                done
                echo "--------------------------------------------------"
                
                read -p "Select backup number to restore (0 to cancel): " RESTORE_INDEX
                if [ "$RESTORE_INDEX" = 0 ] || [ -z "$RESTORE_INDEX" ]; then pause; continue; fi
                if ! [[ "$RESTORE_INDEX" =~ ^[0-9]+$ ]] ||
                   [ "$RESTORE_INDEX" -lt 1 ] || [ "$RESTORE_INDEX" -gt "${#BACKUPS[@]}" ]; then
                    echo "[-] Invalid selection."
                    pause
                    continue
                fi

                SELECTED_BACKUP="${BACKUPS[$((RESTORE_INDEX-1))]}"
                bash "$SCRIPTS_DIR/restore_backup.sh" "$BACKUP_DIR/$SELECTED_BACKUP" ||
                    echo "[-] Restore did not complete. See the error above."
                pause
                ;;
            3)
                clear
                echo "=================================================="
                echo "             Automatic Backup Schedule            "
                echo "=================================================="
                bash "$SCRIPTS_DIR/backup_schedule.sh" show
                echo "--------------------------------------------------"
                echo "1) Daily at 07:00"
                echo "2) Weekly on Sunday at 07:00"
                echo "3) Monthly on day 1 at 07:00"
                echo "4) Disable automatic backups"
                echo "0) Cancel"
                echo "--------------------------------------------------"
                read -r -p "Select choice [0-4]: " SCHEDULE_CHOICE
                case "$SCHEDULE_CHOICE" in
                    1|2|3|4)
                        bash "$SCRIPTS_DIR/backup_schedule.sh" set "$SCHEDULE_CHOICE" ||
                            echo "[-] Backup schedule unchanged."
                        pause
                        ;;
                esac
                ;;
            4)
                mapfile -t DELETE_BACKUPS < <(python3 "$BOT_CODE_DIR/backup_ops.py" list)
                if [ "${#DELETE_BACKUPS[@]}" -eq 0 ]; then
                    echo "[-] No supported local backups found."
                    pause
                    continue
                fi
                echo "Supported local backups:"
                echo "--------------------------------------------------"
                for i in "${!DELETE_BACKUPS[@]}"; do
                    echo "$((i+1))) ${DELETE_BACKUPS[$i]}"
                done
                echo "--------------------------------------------------"
                read -r -p "Select backup number to delete (0 to cancel): " DELETE_INDEX
                if [ "$DELETE_INDEX" = 0 ] || [ -z "$DELETE_INDEX" ]; then pause; continue; fi
                if ! [[ "$DELETE_INDEX" =~ ^[0-9]+$ ]] ||
                   [ "$DELETE_INDEX" -lt 1 ] || [ "$DELETE_INDEX" -gt "${#DELETE_BACKUPS[@]}" ]; then
                    echo "[-] Invalid selection."
                    pause
                    continue
                fi
                DELETE_TARGET="${DELETE_BACKUPS[$((DELETE_INDEX-1))]}"
                read -r -p "Type DELETE to permanently remove $DELETE_TARGET: " DELETE_CONFIRM
                if [ "$DELETE_CONFIRM" != "DELETE" ]; then
                    echo "[-] Deletion cancelled."
                else
                    python3 "$BOT_CODE_DIR/backup_ops.py" delete "$DELETE_TARGET" ||
                        echo "[-] Backup was not deleted. See the error above."
                fi
                pause
                ;;
            5|*) break ;;
        esac
    done
}

# 3. Game Console Interface
game_console() {
    if ! check_mc_running; then
        echo "[-] Error: Minecraft server is not running! Start it first."
        pause
        return
    fi

    if [ -f "$SCRIPTS_DIR/command.sh" ]; then
        "$SCRIPTS_DIR/command.sh"
    else
        echo "[-] command.sh not found!"
    fi
    pause
}

# 4. Smart Telegram Bot Control
bot_manager() {
    while true; do
        clear
        echo "=================================================="
        echo "               Bouloulou Bot Management             "
        echo "=================================================="

        if check_bot_installed; then
            if check_bot_running; then
                echo "[Status] Bot Service: ACTIVE & RUNNING"
            else
                echo "[Status] Bot Service: INSTALLED (STOPPED)"
            fi
            echo "--------------------------------------------------"
            echo "1) Restart Bot Service"
            echo "2) Reconfigure / Update Telegram Credentials"
            echo "3) View / Change Telegram Group Chat ID"
            echo "4) Remove Bot Service (uninstall)"
            echo "5) Back to Main Menu"
            echo "--------------------------------------------------"
            read -p "Select choice [1-5]: " BOT_CHOICE
            case $BOT_CHOICE in
                1) [ -f "$SCRIPTS_DIR/restart_bot.sh" ] && "$SCRIPTS_DIR/restart_bot.sh" ; pause ;;
                2) [ -f "$SCRIPTS_DIR/setup_bot.sh" ] && "$SCRIPTS_DIR/setup_bot.sh" ; pause ;;
                3)
                    python3 "$BOT_CODE_DIR/bot_config.py" show-group "$BOT_DIR/.telegram.env"
                    if python3 "$BOT_CODE_DIR/bot_config.py" set-group "$BOT_DIR/.telegram.env"; then
                        systemctl restart "$BOT_SERVICE"
                    else
                        echo "[-] Invalid group ID or configuration write failed; bot was not restarted."
                    fi
                    pause
                    ;;
                4) [ -f "$SCRIPTS_DIR/remove_bot.sh" ] && "$SCRIPTS_DIR/remove_bot.sh" ; pause ;;
                5|*) break ;;
            esac
        else
            echo "[Status] Bot Service: NOT INSTALLED"
            echo "--------------------------------------------------"
            echo "1) Install & Configure Telegram Bot Now (setup_bot.sh)"
            echo "2) Back to Main Menu"
            echo "--------------------------------------------------"
            read -p "Select choice [1-2]: " BOT_CHOICE
            case $BOT_CHOICE in
                1) [ -f "$SCRIPTS_DIR/setup_bot.sh" ] && "$SCRIPTS_DIR/setup_bot.sh" || echo "[-] setup_bot.sh not found!" ; pause ;;
                2|*) break ;;
            esac
        fi
    done
}

# 5. Smart Installation & Setup Menu
setup_and_maintenance() {
    while true; do
        clear
        echo "=================================================="
        echo "            Installation & Maintenance            "
        echo "=================================================="
        
        echo "Current System Status:"
        if check_mc_installed; then
            echo " - Minecraft Server: INSTALLED"
        else
            echo " - Minecraft Server: NOT INSTALLED"
        fi

        if check_bot_installed; then
            echo " - Bouloulou Bot: INSTALLED"
        else
            echo " - Bouloulou Bot: NOT INSTALLED"
        fi
        echo "--------------------------------------------------"

        if ! check_mc_installed; then
            echo "1) Install Minecraft Server (setup_server.sh)"
        else
            echo "1) Re-configure / Overwrite Minecraft Server (setup_server.sh)"
        fi

        if ! check_bot_installed; then
            echo "2) Install Bouloulou Bot Service (setup_bot.sh)"
        else
            echo "2) Remove Bouloulou Bot Service (remove_bot.sh)"
        fi
        echo "3) Back to Main Menu"
        echo "--------------------------------------------------"

        read -p "Select choice [1-3]: " M_CHOICE
        case $M_CHOICE in
            1) 
                if [ -f "$SCRIPTS_DIR/setup_server.sh" ]; then
                    "$SCRIPTS_DIR/setup_server.sh"
                else
                    echo "[-] setup_server.sh not found!"
                fi
                pause
                ;;
            2)
                if ! check_bot_installed; then
                    [ -f "$SCRIPTS_DIR/setup_bot.sh" ] && "$SCRIPTS_DIR/setup_bot.sh" || echo "[-] setup_bot.sh not found!"
                else
                    [ -f "$SCRIPTS_DIR/remove_bot.sh" ] && "$SCRIPTS_DIR/remove_bot.sh" || echo "[-] remove_bot.sh not found!"
                fi
                pause
                ;;
            3|*) break ;;
        esac
    done
}

# Main Interactive Loop (Home Menu)
while true; do
    clear
    echo "=================================================="
    echo "       BOULOULOU SYSTEM CONTROL CENTER (MANAGER)    "
    echo "=================================================="
    echo " Developer : Alaa Mekibes                          "
    echo " GitHub    : https://github.com/alaa-mekibes      "
    INSTALLED_VERSION=$(cat "$VERSION_FILE" 2>/dev/null || echo "unknown")
    echo " Version   : $INSTALLED_VERSION"
    echo "=================================================="
    
    MC_STATUS="STOPPED"
    check_mc_running && MC_STATUS="RUNNING"
    ! check_mc_installed && MC_STATUS="NOT INSTALLED"

    BOT_STATUS="NOT INSTALLED"
    check_bot_installed && BOT_STATUS="INSTALLED"
    check_bot_running && BOT_STATUS="RUNNING"

    echo " [Server: $MC_STATUS]  |  [Bot: $BOT_STATUS]"
    [ -z "$IDLE_PAUSE_NOTICE" ] || echo "$IDLE_PAUSE_NOTICE"
    echo "=================================================="
    echo " 1) Server Status & Power Control"
    echo " 2) Interactive In-Game Console (rcon)"
    echo " 3) Backup Manager & Server Restore"
    echo " 4) Bouloulou Telegram Bot Manager"
    echo " 5) Setup & Installation Center"
    echo " 6) Manage In-Game Backup Admins (!backup)"
    echo " 7) Update Bouloulou (GitHub releases)"
    echo " 8) Manage Fake Player Rules"
    echo " 9) Optional Web Dashboard (SSH tunnel)"
    echo " type 'exit' to Close Control Panel"
    echo "=================================================="
    read -p "Enter choice or command: " MAIN_CHOICE

    if [[ "$MAIN_CHOICE" == "exit" ]]; then
        echo "[+] Exiting Control Panel. Goodbye!"
        exit 0
    fi

    case $MAIN_CHOICE in
        1) server_status ;;
        2) game_console ;;
        3) backup_manager ;;
        4) bot_manager ;;
        5) setup_and_maintenance ;;
        6) manage_backup_players ;;
        7) [ -f "$SCRIPTS_DIR/update.sh" ] && "$SCRIPTS_DIR/update.sh" ; pause ;;
        8) manage_fake_players ;;
        9) . "$SCRIPTS_DIR/dashboard.sh"; dashboard_menu ;;
        *) 
           echo "[-] Invalid option! Type 'exit' to quit the panel."
           sleep 1
           ;;
    esac
done
