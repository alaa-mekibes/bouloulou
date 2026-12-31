#!/usr/bin/env bash
# Local entry point for an isolated, fake-data dashboard on the Ubuntu test host.
set -euo pipefail

usage() {
    echo "Usage: bash scripts/preview_dashboard.sh {start|restart|stop|status}"
    echo "Set BOULOLOU_PREVIEW_HOST to override alaa@192.168.1.100."
}

remote() {
    local action="$1" root="$HOME/.local/share/bouloulou-preview-8788"
    local source="$root/source" run="$root/run" pid process attempt code go
    umask 077
    if [[ ! -f "$root/.preview-owned" ]]; then
        echo "Refusing to use an unowned preview directory." >&2
        exit 1
    fi

    owned_pid() {
        local file="$1" expected="$2" command_line
        [[ -f "$file" ]] || return 1
        IFS= read -r pid < "$file" || return 1
        [[ "$pid" =~ ^[0-9]+$ ]] || return 1
        [[ -r "/proc/$pid/cmdline" ]] || return 1
        command_line="$(tr '\0' ' ' < "/proc/$pid/cmdline")"
        [[ "$command_line" == *"$expected"* ]]
    }

    stop_processes() {
        local file expected stopped_pid still_running
        local -a stopped=()
        for file in "$run/dashboard.pid" "$run/broker.pid"; do
            if [[ "$file" == *dashboard.pid ]]; then
                expected="$run/dashboard serve "
            else
                expected="$source/scripts/preview_broker.py --socket "
            fi
            if owned_pid "$file" "$expected"; then
                kill "$pid"
                stopped+=("$pid")
            elif [[ -f "$file" ]]; then
                echo "Refusing to signal an unrecognized process in $file." >&2
                exit 1
            fi
            rm -f -- "$file"
        done
        for attempt in {1..20}; do
            still_running=0
            for stopped_pid in "${stopped[@]}"; do
                if kill -0 "$stopped_pid" 2>/dev/null; then
                    still_running=1
                fi
            done
            if (( still_running == 0 )); then
                break
            fi
            sleep 0.2
        done
        (( still_running == 0 )) || {
            echo "Preview processes have not exited." >&2
            exit 1
        }
        if [[ -e "$run/broker.sock" ]]; then
            python3 - "$run/broker.sock" <<'PY'
import os
import socket
import stat
import sys

path = sys.argv[1]
if not stat.S_ISSOCK(os.lstat(path).st_mode):
    raise SystemExit("Refusing to remove a non-socket preview path.")
with socket.socket(socket.AF_UNIX) as client:
    client.settimeout(1)
    try:
        client.connect(path)
    except ConnectionRefusedError:
        os.unlink(path)
    else:
        raise SystemExit("Preview broker still accepts connections.")
PY
        fi
        [[ ! -e "$run/broker.sock" ]] || {
            echo "Preview broker did not release its socket." >&2
            exit 1
        }
        echo "Preview stopped."
    }

    mkdir -p -- "$run"
    chmod 700 "$root" "$run"
    case "$action" in
        stop) stop_processes; return ;;
        status)
            if owned_pid "$run/dashboard.pid" "$run/dashboard serve "; then
                echo "Dashboard running (PID $pid) on 127.0.0.1:8788"
            else
                echo "Dashboard not running."
            fi
            return ;;
        restart) stop_processes ;;
        start)
            if owned_pid "$run/dashboard.pid" "$run/dashboard serve "; then
                echo "Preview already running. Use restart to rebuild it." >&2
                exit 1
            fi ;;
        *) usage; exit 2 ;;
    esac

    python3 - <<'PY'
import socket
s = socket.socket()
try:
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", 8788))
except OSError:
    raise SystemExit("Port 8788 is already in use; refusing to replace its listener.")
finally:
    s.close()
PY
    [[ ! -e "$run/broker.sock" ]] || {
        echo "A broker socket already exists. Refusing to replace it." >&2
        exit 1
    }
    command -v npm >/dev/null
    go="$HOME/.local/share/bouloulou-dev/go/bin/go"
    [[ -x "$go" ]] || go="$(command -v go)"
    (cd "$source/web/assets" && npm ci --no-audit --no-fund && npm run build:css)
    (cd "$source/web" && "$go" build -o "$run/dashboard" ./cmd/dashboard)

    if [[ ! -f "$run/dashboard.db" ]]; then
        local password
        password="$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"
        printf '%s\n' "$password" | "$run/dashboard" admin bootstrap --db "$run/dashboard.db"
        printf '%s\n' "$password" > "$run/password"
        chmod 600 "$run/password" "$run/dashboard.db"
    fi
    nohup python3 "$source/scripts/preview_broker.py" --socket "$run/broker.sock" \
        </dev/null >"$run/broker.log" 2>&1 &
    echo "$!" > "$run/broker.pid"
    nohup "$run/dashboard" serve --db "$run/dashboard.db" \
        --broker "$run/broker.sock" --listen "127.0.0.1:8788" \
        </dev/null >"$run/dashboard.log" 2>&1 &
    echo "$!" > "$run/dashboard.pid"
    code=""
    for attempt in {1..30}; do
        code="$(curl --silent --max-time 2 --output /dev/null \
            --write-out '%{http_code}' "http://127.0.0.1:8788/login" || true)"
        [[ "$code" == "200" ]] && break
        sleep 0.2
    done
    if [[ "$code" != "200" ]]; then
        echo "Preview did not serve /login; check $run/dashboard.log" >&2
        stop_processes
        exit 1
    fi
    echo "Preview /login: HTTP $code"
    echo "Username: admin"
    echo "Password: $(<"$run/password")"
    echo "Test data only; the broker cannot mutate the real server."
}

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
    usage
    exit 0
fi
if [[ "${1:-}" == "--remote" ]]; then
    remote "${2:-}"
    exit
fi
action="${1:-}"
case "$action" in
    start|restart|stop|status) ;;
    *) usage; exit 2 ;;
esac
host="${BOULOLOU_PREVIEW_HOST:-alaa@192.168.1.100}"
remote_script='.local/share/bouloulou-preview-8788/source/scripts/preview_dashboard.sh'
if [[ "$action" == "start" || "$action" == "restart" ]]; then
    repo="$(git rev-parse --show-toplevel)"
    cd "$repo"
    git ls-files -z --cached --others --exclude-standard -- \
        .gitignore .github VERSION README.md README.ar.md bot docs language scripts tests web |
    while IFS= read -r -d '' file; do
        case "$file" in
            *.env|*.env.*|*/.telegram.env|*.db|*.sqlite|*.key|*/node_modules/*)
                continue ;;
        esac
        printf '%s\0' "$file"
    done |
    tar --null --files-from - -cf - |
    ssh "$host" 'set -eu; root="$HOME/.local/share/bouloulou-preview-8788"; if [ -e "$root" ] && [ ! -f "$root/.preview-owned" ]; then echo "Refusing unowned preview directory" >&2; exit 1; fi; mkdir -p "$root/source"; touch "$root/.preview-owned"; chmod 700 "$root"; tar -xf - -C "$root/source"; sed -i "s/\r$//" "$root/source/scripts/preview_dashboard.sh"'
fi
ssh "$host" "bash ~/$remote_script --remote $action"
