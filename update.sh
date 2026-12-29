#!/bin/bash
set -euo pipefail

REPO_DIR="/root/bouloulou"
BACKUP_ROOT="/root/bouloulou-backups"
BOT_SERVICE="bouloulou.service"

restore_files() {
  local f missing_only="${1:-0}"
  for f in "${PRESENT_FILES[@]}"; do
    if [ "$missing_only" = 1 ] && { [ -e "$f" ] || [ -L "$f" ]; }; then
      continue
    fi
    if ! cp -a -- "$SNAPSHOT_DIR/$f" "$f"; then
      echo "[-] Could not restore $f from $SNAPSHOT_DIR"
      return 1
    fi
  done
}

restore_executables() {
  chmod +x manager.sh setup_server.sh setup_docker.sh setup_bot.sh restart_bot.sh remove_bot.sh command.sh backup.sh update.sh 2>/dev/null || true
  chmod +x bouloulou.py 2>/dev/null || true
}

bot_is_healthy() {
  local restarts
  sleep 3
  if ! systemctl is-active --quiet "$BOT_SERVICE"; then
    return 1
  fi
  restarts=$(systemctl show -p NRestarts --value "$BOT_SERVICE") || return 1
  [[ "$restarts" =~ ^[0-9]+$ ]] && (( restarts == OLD_RESTARTS || restarts == 0 ))
}

rollback() {
  local failed=0
  echo "[-] Update failed. Rolling back to $OLD_COMMIT..."
  if ! git -c core.fileMode=false checkout --detach "$OLD_COMMIT"; then
    echo "[-] Rollback checkout FAILED. Manual recovery: git -C $REPO_DIR -c core.fileMode=false checkout --detach $OLD_COMMIT"
    failed=1
  fi
  restore_files || failed=1
  restore_executables
  if [ "$SERVICE_INSTALLED" = 1 ]; then
    if ! systemctl daemon-reload || ! systemctl restart "$BOT_SERVICE"; then
      echo "[-] Rollback bot restart FAILED; inspect: systemctl status $BOT_SERVICE"
      failed=1
    elif [ "$SERVICE_WAS_ACTIVE" = 1 ] && ! bot_is_healthy; then
      echo "[-] Rollback bot health FAILED; inspect: systemctl status $BOT_SERVICE"
      failed=1
    fi
  fi
  if [ "$failed" -ne 0 ]; then
    echo "[-] Recovery incomplete. Client file snapshot: $SNAPSHOT_DIR"
  else
    echo "[+] Previous commit and client files restored. Snapshot: $SNAPSHOT_DIR"
  fi
}

preflight_release() {
  local commit="$1" file
  local temp
  temp=$(mktemp -d) || return 1
  echo "[+] Checking target release in $temp..."
  if ! git archive "$commit" | tar -x -C "$temp"; then
    echo "[-] Could not extract the target release."
    rm -rf -- "$temp"
    return 1
  fi
  if ! command -v python3 >/dev/null 2>&1; then
    echo "[-] python3 is required to check the release."
    rm -rf -- "$temp"
    return 1
  fi
  while IFS= read -r -d '' file; do
    if ! bash -n "$file"; then
      echo "[-] Invalid shell syntax: $file"
      rm -rf -- "$temp"
      return 1
    fi
  done < <(find "$temp" -type f -name '*.sh' -print0)
  while IFS= read -r -d '' file; do
    if ! python3 -m py_compile "$file"; then
      echo "[-] Invalid Python syntax: $file"
      rm -rf -- "$temp"
      return 1
    fi
  done < <(find "$temp" -type f -name '*.py' -print0)
  rm -rf -- "$temp"
}

on_exit() {
  local status="$1"
  trap - EXIT INT TERM
  if [ "$status" -ne 0 ]; then
    rollback
  fi
}

main() {
if [ "$EUID" -ne 0 ]; then
  echo "[-] Please run this script with root privileges (sudo)."
  exit 1
fi

cd "$REPO_DIR"

if [ ! -d .git ]; then
  echo "[-] No Git checkout found in $REPO_DIR."
  echo "    Updates require a clone-based install; this directory was copied without .git."
  exit 1
fi

if ! git remote get-url origin >/dev/null 2>&1; then
  echo "[-] Git remote 'origin' is missing. Cannot fetch releases."
  exit 1
fi

DIRTY=$(git -c core.fileMode=false status --porcelain --untracked-files=no)
if [ -n "$DIRTY" ]; then
  echo "[-] Tracked files have local modifications. Update refused:"
  echo "$DIRTY"
  echo "    Commit, stash, or revert them before updating. Files listed in .gitignore are safe."
  exit 1
fi

CURRENT_VERSION=$(cat VERSION 2>/dev/null || echo "unknown")
echo "=================================================="
echo "              BOULOULOU UPDATER                   "
echo "=================================================="
echo " Installed version : $CURRENT_VERSION"

echo "[+] Fetching release tags..."
if ! git fetch origin --tags >/dev/null; then
  echo "[-] Could not fetch tags from origin. Check network access and Git credentials."
  exit 1
fi

TAGS=$(git tag --sort=-version:refname)
if [ -z "$TAGS" ]; then
  echo "[-] No release tags found. Ask the maintainer to publish a tagged release."
  exit 1
fi

echo "[+] Available releases (newest first):"
printf '%s\n' "$TAGS" | sed 's/^/    /'
LATEST_TAG=$(printf '%s\n' "$TAGS" | sed -n '1p')
echo ""
read -r -p "Enter target tag [${LATEST_TAG}]: " TARGET_TAG
TARGET_TAG=${TARGET_TAG:-$LATEST_TAG}

if ! git rev-parse -q --verify "refs/tags/${TARGET_TAG}" >/dev/null; then
  echo "[-] Tag '${TARGET_TAG}' does not exist locally."
  exit 1
fi

TARGET_COMMIT=$(git rev-parse "${TARGET_TAG}^{commit}")
HEAD_COMMIT=$(git rev-parse HEAD)
if [ "$TARGET_COMMIT" = "$HEAD_COMMIT" ]; then
  echo "[+] Already on ${TARGET_TAG}. Nothing to do."
  exit 0
fi

OLD_REF=$(git describe --tags --always 2>/dev/null || git rev-parse --short HEAD)
OLD_COMMIT=$HEAD_COMMIT
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
mkdir -p "$BACKUP_ROOT"
SNAPSHOT_DIR=$(mktemp -d "$BACKUP_ROOT/${TIMESTAMP}.XXXXXX")

USER_FILES=(
  ".telegram.env"
  "texts.json"
  "responses.json"
  "stats.json"
  "state.json"
  "tg_offset"
  "ambient_state.json"
  "fake_players.json"
  "backup_players.json"
  "backup.log"
)

PRESENT_FILES=()
for f in "${USER_FILES[@]}"; do
  if [ -n "$(git ls-tree -r --name-only "$TARGET_COMMIT" -- "$f")" ]; then
    echo "[-] Target release tracks client-owned file $f; refusing to overwrite it."
    exit 1
  fi
done
while IFS= read -r -d '' f; do
  if [ -n "$(git ls-tree -r --name-only "$TARGET_COMMIT" -- "$f")" ]; then
    echo "[-] Target release would overwrite ignored client file $f; refusing update."
    exit 1
  fi
done < <(git ls-files --others --ignored --exclude-standard --directory -z)
echo "[+] Snapshotting client-owned files to $SNAPSHOT_DIR"
for f in "${USER_FILES[@]}"; do
  if [ -e "$f" ] || [ -L "$f" ]; then
    cp -a "$f" "$SNAPSHOT_DIR/"
    PRESENT_FILES+=("$f")
    echo "    saved: $f"
  fi
done

echo "[+] Changes from ${OLD_REF} to ${TARGET_TAG}:"
git log --oneline --no-decorate "${OLD_REF}..${TARGET_TAG}" | sed -n '1,20p'
echo ""
read -r -p "Proceed with update to ${TARGET_TAG}? [y/N]: " CONFIRM
if [[ ! "$CONFIRM" =~ ^[Yy]$ ]]; then
  echo "[-] Update cancelled. Snapshot kept at $SNAPSHOT_DIR"
  exit 0
fi

if ! preflight_release "$TARGET_COMMIT"; then
  echo "[-] Release preflight failed; the installed version is unchanged."
  exit 1
fi

SERVICE_INSTALLED=0
SERVICE_WAS_ACTIVE=0
OLD_RESTARTS=0
if systemctl cat "$BOT_SERVICE" >/dev/null 2>&1; then
  SERVICE_INSTALLED=1
  if systemctl is-active --quiet "$BOT_SERVICE"; then
    SERVICE_WAS_ACTIVE=1
    OLD_RESTARTS=$(systemctl show -p NRestarts --value "$BOT_SERVICE")
    if [[ ! "$OLD_RESTARTS" =~ ^[0-9]+$ ]]; then
      echo "[-] Cannot read bot restart count; refusing update."
      exit 1
    fi
  fi
fi

trap 'on_exit $?' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
echo "[+] Checking out ${TARGET_TAG}..."
if ! git -c core.fileMode=false checkout --detach "$TARGET_COMMIT"; then
  echo "[-] Checkout failed."
  exit 1
fi

NEW_VERSION=$(cat VERSION 2>/dev/null || true)
if [ "$NEW_VERSION" != "$TARGET_TAG" ]; then
  echo "[-] VERSION file (${NEW_VERSION:-missing}) does not match tag ${TARGET_TAG}."
  exit 1
fi

echo "[+] Restoring client-owned files..."
restore_files 1
restore_executables

if [ "$SERVICE_INSTALLED" = 1 ]; then
  echo "[+] Reloading systemd and restarting $BOT_SERVICE..."
  systemctl daemon-reload
  systemctl restart "$BOT_SERVICE"
  if [ "$SERVICE_WAS_ACTIVE" = 1 ]; then
    if ! bot_is_healthy; then
      echo "[-] Bot did not remain healthy after restart (activity or restart count)."
      exit 1
    fi
  fi
else
  echo "[i] Bot service is not installed; skipping service restart."
fi

trap - EXIT INT TERM
echo "=================================================="
echo "[✓] Bouloulou is now at ${NEW_VERSION}."
echo "    Snapshot: $SNAPSHOT_DIR"
echo "    Release notes: https://github.com/alaa-mekibes/bouloulou/releases"
echo "=================================================="
}

main "$@"
