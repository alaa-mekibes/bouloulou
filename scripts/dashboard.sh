#!/bin/bash
# Optional dashboard lifecycle. Sourcing defines functions for rootless fixture tests.

DASHBOARD_ROOT="/root/bouloulou"
DASHBOARD_STATE="/var/lib/bouloulou-dashboard"
DASHBOARD_RELEASES="/opt/bouloulou-dashboard/releases"
DASHBOARD_CURRENT="/opt/bouloulou-dashboard/current"
DASHBOARD_UNITS="/etc/systemd/system"
DASHBOARD_CONFIG="/etc/bouloulou-dashboard/port.conf"
DASHBOARD_CACHE="/var/cache/bouloulou-dashboard"
DASHBOARD_USER="bouloulou-dashboard"
DASHBOARD_BROKER_UNIT="bouloulou-dashboard-broker.service"
DASHBOARD_WEB_UNIT="bouloulou-dashboard.service"
DASHBOARD_BIN="$DASHBOARD_CURRENT/dashboard"

dashboard_validate_port() {
    [[ "$1" =~ ^[0-9]{1,5}$ ]] && (( 10#$1 >= 1 && 10#$1 <= 65535 ))
}

dashboard_run_admin() {
    local action="$1" password="$2" db="$3"
    printf '%s\n' "$password" |
        runuser -u "$DASHBOARD_USER" -- "$DASHBOARD_BIN" admin "$action" --db "$db"
}

dashboard_needs_bootstrap() {
    local db="$1"
    [ ! -L "$db" ] || return 2
    python3 - "$db" <<'PY'
import sqlite3
import sys

try:
    with sqlite3.connect(sys.argv[1]) as conn:
        has_admin = conn.execute("SELECT id FROM admin WHERE id = 1").fetchone()
except sqlite3.Error:
    sys.exit(2)
sys.exit(1 if has_admin else 0)
PY
}

dashboard_status() {
    if [ ! -f "$DASHBOARD_UNITS/$DASHBOARD_WEB_UNIT" ]; then
        echo "Dashboard is not installed."
        return 0
    fi
    local port=""
    if [ -r "$DASHBOARD_CONFIG" ]; then
        port="$(sed -n 's/^BOULOLOU_LISTEN=127\.0\.0\.1:\([0-9]*\)$/\1/p' "$DASHBOARD_CONFIG")"
    fi
    echo "Dashboard: $(systemctl is-active "$DASHBOARD_WEB_UNIT" 2>/dev/null)"
    echo "Broker: $(systemctl is-active "$DASHBOARD_BROKER_UNIT" 2>/dev/null)"
    [ -z "$port" ] || echo "Access through an SSH tunnel: http://localhost:$port/login"
}

dashboard_arch() {
    case "$(uname -m)" in
        x86_64) echo amd64 ;;
        aarch64) echo arm64 ;;
        *) echo "Unsupported dashboard architecture." >&2; return 1 ;;
    esac
}

dashboard_fetch_pair() {
    local release="$1" arch="$2" destination="$3"
    local base="https://github.com/alaa-mekibes/bouloulou/releases/download/$release"
    local name
    if [ -n "${BOULOLOU_DASHBOARD_ARTIFACT_DIR:-}" ]; then
        [[ "$BOULOLOU_DASHBOARD_ARTIFACT_DIR" = /* ]] ||
            { echo "Staging artifact directory must be absolute." >&2; return 1; }
        for name in manifest.json "dashboard-linux-$arch" "broker-$release.zip"; do
            cp -- "$BOULOLOU_DASHBOARD_ARTIFACT_DIR/$name" "$destination/$name" ||
                return 1
        done
        return 0
    fi
    for name in manifest.json "dashboard-linux-$arch" "broker-$release.zip"; do
        curl --fail --location --silent --show-error --proto '=https' \
            --proto-redir '=https' --max-redirs 5 --max-time 90 \
            --max-filesize 41943040 --output "$destination/$name" "$base/$name" ||
            return 1
    done
}

dashboard_remove_install_cache() {
    local cache="$1" release="$2"
    rm -f -- "$cache/manifest.json" "$cache/dashboard-linux-amd64" \
        "$cache/dashboard-linux-arm64" "$cache/broker-$release.zip"
    rmdir -- "$cache" 2>/dev/null || :
}

dashboard_install() (
    local release arch pin cache="" stage="" password="" install_mutated=0
    dashboard_install_cleanup() {
        local status="$1" safe=1
        trap - EXIT INT TERM
        if [ "$status" -ne 0 ]; then
            if [ "$install_mutated" = 1 ] && ! dashboard_rollback_install; then
                safe=0
                echo "Dashboard install may still be active; leave staged pair in place for manual recovery." >&2
            fi
            if [ "$safe" = 1 ] && [ -n "$stage" ]; then
                dashboard_remove_stage "$stage"
            fi
        fi
        if [ -n "$cache" ]; then
            dashboard_remove_install_cache "$cache" "$release"
        fi
        exit "$status"
    }
    trap 'dashboard_install_cleanup $?' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    release="$(tr -d '\r\n' < "$DASHBOARD_ROOT/VERSION")" || return 1
    arch="$(dashboard_arch)" || return 1
    pin="$DASHBOARD_ROOT/web/packaging/release-pins/$release.sha256"
    if [ ! -f "$pin" ]; then
        echo "No pinned artifact manifest for $release. Dashboard installation is unavailable until its release artifacts are published." >&2
        return 1
    fi
    if [ -e "$DASHBOARD_UNITS/$DASHBOARD_WEB_UNIT" ] ||
       [ -e "$DASHBOARD_UNITS/$DASHBOARD_BROKER_UNIT" ] ||
       [ -e "$DASHBOARD_CURRENT" ] || [ -L "$DASHBOARD_CURRENT" ] ||
       [ -e "$DASHBOARD_CONFIG" ]; then
        echo "Dashboard installation already exists; use start/status or repair from bll." >&2
        return 1
    fi
    install -d -m 0700 "$DASHBOARD_CACHE" || return 1
    cache="$(mktemp -d "$DASHBOARD_CACHE/.download.XXXXXXXX")" || return 1
    if ! dashboard_fetch_pair "$release" "$arch" "$cache" ||
       ! python3 "$DASHBOARD_ROOT/web/packaging/verify.py" verify \
           "$release" "$arch" "$pin" "$cache"; then
        echo "Artifact pair was not installed; download or verification failed." >&2
        return 1
    fi
    if [ -L "$DASHBOARD_STATE" ] || [ -L "$DASHBOARD_RELEASES" ]; then
        echo "Dashboard path is a symlink; refusing installation." >&2
        return 1
    fi
    if ! getent passwd "$DASHBOARD_USER" >/dev/null; then
        useradd --system --user-group --home-dir "$DASHBOARD_STATE" \
            --shell /usr/sbin/nologin "$DASHBOARD_USER" || return 1
    fi
    install -d -o "$DASHBOARD_USER" -g "$DASHBOARD_USER" -m 0700 "$DASHBOARD_STATE" || return 1
    install -d -m 0755 "$DASHBOARD_RELEASES" || return 1
    stage="$(mktemp -d "$DASHBOARD_RELEASES/.install.XXXXXXXX")" || return 1
    install -d -m 0755 "$stage/broker" || return 1
    if ! install -m 0755 "$cache/dashboard-linux-$arch" "$stage/dashboard" ||
        ! python3 -m zipfile -e "$cache/broker-$release.zip" "$stage/broker"; then
        echo "Unable to stage the verified pair." >&2
        return 1
    fi
    chmod 0755 "$stage"
    chmod 0755 "$stage/broker"
    chmod 0644 "$stage/broker/"*.py
    if ! install -d -m 0755 "$(dirname "$DASHBOARD_CONFIG")"; then
        return 1
    fi
    install_mutated=1
    if ! printf 'BOULOLOU_LISTEN=127.0.0.1:8787\n' > "$DASHBOARD_CONFIG"; then
        return 1
    fi
    chmod 0644 "$DASHBOARD_CONFIG"
    if ! ln -s "$stage" "$DASHBOARD_CURRENT"; then
        return 1
    fi
    DASHBOARD_BIN="$DASHBOARD_CURRENT/dashboard"
    local needs_bootstrap=0
    if [ -f "$DASHBOARD_STATE/admin.db" ]; then
        if dashboard_needs_bootstrap "$DASHBOARD_STATE/admin.db"; then
            needs_bootstrap=1
        else
            case "$?" in
                1) : ;;
                *) echo "Administrator database cannot be inspected; refusing installation." >&2
                   return 1 ;;
            esac
        fi
    else
        needs_bootstrap=1
    fi
    if [ "$needs_bootstrap" -eq 1 ]; then
        read -r -s -p "New dashboard administrator password: " password
        echo
        if ! dashboard_run_admin bootstrap "$password" "$DASHBOARD_STATE/admin.db"; then
            password=""
            return 1
        fi
        password=""
    fi
    if ! install -m 0644 "$DASHBOARD_ROOT/web/packaging/$DASHBOARD_BROKER_UNIT" \
            "$DASHBOARD_UNITS/$DASHBOARD_BROKER_UNIT" ||
       ! install -m 0644 "$DASHBOARD_ROOT/web/packaging/$DASHBOARD_WEB_UNIT" \
            "$DASHBOARD_UNITS/$DASHBOARD_WEB_UNIT" ||
       ! systemctl daemon-reload ||
       ! systemctl enable --now "$DASHBOARD_BROKER_UNIT" ||
       ! systemctl enable --now "$DASHBOARD_WEB_UNIT" ||
       ! systemctl is-active --quiet "$DASHBOARD_BROKER_UNIT" ||
       ! systemctl is-active --quiet "$DASHBOARD_WEB_UNIT" ||
        [ ! -S /run/bouloulou-dashboard/broker.sock ]; then
        echo "Dashboard service failed health checks; rolling back dashboard units only." >&2
        return 1
    fi
    echo "Dashboard installed. Open http://localhost:8787/login through an SSH tunnel."
)

dashboard_rollback_install() {
    systemctl disable --now "$DASHBOARD_WEB_UNIT" "$DASHBOARD_BROKER_UNIT" >/dev/null 2>&1 || :
    local unit state
    for unit in "$DASHBOARD_WEB_UNIT" "$DASHBOARD_BROKER_UNIT"; do
        state="$(systemctl show -p ActiveState --value "$unit" 2>/dev/null)" || state=""
        case "$state" in
            inactive|failed) : ;;
            *) echo "Dashboard $unit may still be active; manual recovery required. Units and current pair retained." >&2
               return 1 ;;
        esac
    done
    rm -f "$DASHBOARD_UNITS/$DASHBOARD_WEB_UNIT" "$DASHBOARD_UNITS/$DASHBOARD_BROKER_UNIT"
    systemctl daemon-reload >/dev/null 2>&1 || :
    rm -f "$DASHBOARD_CURRENT" "$DASHBOARD_CONFIG"
    # Administrator state is retained even if bootstrap or service startup failed.
}

dashboard_remove_stage() {
    local stage="$1" module
    rm -f -- "$stage/dashboard"
    for module in dashboard_broker.py server_ops.py operation_lock.py backup_ops.py bot_ops.py mc_stats.py server_settings.py bot_config.py fake_players.py; do
        rm -f -- "$stage/broker/$module"
    done
    rmdir -- "$stage/broker" "$stage" 2>/dev/null || :
}

dashboard_start() {
    [ -f "$DASHBOARD_UNITS/$DASHBOARD_WEB_UNIT" ] || { echo "Install the dashboard first." >&2; return 1; }
    systemctl start "$DASHBOARD_BROKER_UNIT" &&
        systemctl start "$DASHBOARD_WEB_UNIT" &&
        systemctl is-active --quiet "$DASHBOARD_BROKER_UNIT" &&
        systemctl is-active --quiet "$DASHBOARD_WEB_UNIT"
}

dashboard_set_port() {
    local port="$1" previous
    dashboard_validate_port "$port" || { echo "Enter a TCP port from 1 to 65535." >&2; return 1; }
    [ -f "$DASHBOARD_CONFIG" ] || { echo "Install the dashboard first." >&2; return 1; }
    previous="$(<"$DASHBOARD_CONFIG")"
    printf 'BOULOLOU_LISTEN=127.0.0.1:%s\n' "$port" > "$DASHBOARD_CONFIG" ||
        return 1
    if ! systemctl restart "$DASHBOARD_WEB_UNIT"; then
        printf '%s\n' "$previous" > "$DASHBOARD_CONFIG"
        systemctl restart "$DASHBOARD_WEB_UNIT" >/dev/null 2>&1 || :
        return 1
    fi
}

dashboard_reset_password() {
    local password
    [ -f "$DASHBOARD_STATE/admin.db" ] || { echo "No administrator database." >&2; return 1; }
    read -r -s -p "New dashboard administrator password: " password
    echo
    dashboard_run_admin reset "$password" "$DASHBOARD_STATE/admin.db"
    local result=$?
    password=""
    return "$result"
}

dashboard_uninstall() {
    local erase="${1:-no}"
    systemctl disable --now "$DASHBOARD_WEB_UNIT" "$DASHBOARD_BROKER_UNIT" >/dev/null 2>&1 || :
    rm -f "$DASHBOARD_UNITS/$DASHBOARD_WEB_UNIT" "$DASHBOARD_UNITS/$DASHBOARD_BROKER_UNIT"
    systemctl daemon-reload >/dev/null 2>&1 || :
    rm -f "$DASHBOARD_CURRENT" "$DASHBOARD_CONFIG"
    if [ "$erase" = "yes" ]; then
        echo "Removing administrator database and sessions."
        rm -f "$DASHBOARD_STATE/admin.db" "$DASHBOARD_STATE/admin.db-shm" \
            "$DASHBOARD_STATE/admin.db-wal"
    else
        echo "Keep administrator database and sessions for a later reinstall (default)."
    fi
    echo "Minecraft and the Telegram bot were not changed."
}

dashboard_menu() {
    local choice port confirm
    while true; do
        if [ -t 1 ] && [ -n "${TERM:-}" ]; then
            clear
        fi
        echo "=================================================="
        echo "            BOULOLOU DASHBOARD"
        echo "=================================================="
        dashboard_status
        echo "=================================================="
        echo "1) Status"
        echo "2) Install"
        echo "3) Start"
        echo "4) Stop"
        echo "5) Restart"
        echo "6) Change loopback port"
        echo "7) Reset password"
        echo "8) Uninstall"
        echo "0) Back"
        echo "=================================================="
        read -r -p "Choice: " choice || return 0
        case "$choice" in
            0) return 0 ;;
            1) dashboard_status ;;
            2) dashboard_install ;;
            3) dashboard_start ;;
            4) systemctl stop "$DASHBOARD_WEB_UNIT" "$DASHBOARD_BROKER_UNIT" ;;
            5) dashboard_start && systemctl restart "$DASHBOARD_BROKER_UNIT" "$DASHBOARD_WEB_UNIT" ;;
            6) read -r -p "Loopback TCP port: " port && dashboard_set_port "$port" ;;
            7) dashboard_reset_password ;;
            8)
                read -r -p "Uninstall dashboard services (yes/no)? " confirm
                if [ "$confirm" = "yes" ]; then
                    read -r -p "Delete administrator database too (yes/no, default no)? " confirm
                    dashboard_uninstall "$confirm"
                fi ;;
            *) echo "Unknown choice." >&2 ;;
        esac
        echo
        echo "Press [Enter] to return to the Dashboard menu..."
        read -r || return 0
    done
}

dashboard_main() {
    if [ "$EUID" -ne 0 ]; then
        echo "Dashboard management requires root (use bll)." >&2
        return 1
    fi
    case "${1:-}" in
        status) dashboard_status ;;
        install) dashboard_install ;;
        start) dashboard_start ;;
        stop) systemctl stop "$DASHBOARD_WEB_UNIT" "$DASHBOARD_BROKER_UNIT" ;;
        restart) dashboard_start && systemctl restart "$DASHBOARD_BROKER_UNIT" "$DASHBOARD_WEB_UNIT" ;;
        set-port) dashboard_set_port "${2:-}" ;;
        reset-password) dashboard_reset_password ;;
        uninstall)
            local confirm erase
            read -r -p "Uninstall dashboard services (yes/no)? " confirm
            [ "$confirm" = "yes" ] || return 1
            read -r -p "Delete administrator database too (yes/no, default no)? " erase
            dashboard_uninstall "$erase" ;;
        *) echo "usage: dashboard.sh {status|install|start|stop|restart|set-port|reset-password|uninstall}" >&2; return 2 ;;
    esac
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    dashboard_main "$@"
fi
