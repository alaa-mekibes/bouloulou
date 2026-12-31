#!/bin/bash
set -euo pipefail

REPO_DIR="/root/bouloulou"
BACKUP_ROOT="/root/bouloulou-backups"
BOT_SERVICE="bouloulou.service"
BLL_FILE="/usr/local/bin/bll"
SERVICE_FILE="/etc/systemd/system/bouloulou.service"
LEGACY_BOT_SCRIPT="/root/bouloulou/bouloulou.py"
NEW_BOT_SCRIPT="/root/bouloulou/bot/bouloulou.py"
LEGACY_BACKUP_SCRIPT="/root/bouloulou/backup.sh"
NEW_BACKUP_SCRIPT="/root/bouloulou/scripts/backup.sh"
DASHBOARD_CURRENT="/opt/bouloulou-dashboard/current"
DASHBOARD_RELEASES="/opt/bouloulou-dashboard/releases"
DASHBOARD_WEB_UNIT="/etc/systemd/system/bouloulou-dashboard.service"
DASHBOARD_BROKER_UNIT="/etc/systemd/system/bouloulou-dashboard-broker.service"
DASHBOARD_NEW_CACHE=""
DASHBOARD_INSTALLED=0
DASHBOARD_WEB_WAS_ACTIVE=0
DASHBOARD_BROKER_WAS_ACTIVE=0
DASHBOARD_OLD_TARGET=""
DASHBOARD_NEW_STAGE=""

dashboard_remove_cache() {
  if [ -n "$DASHBOARD_NEW_CACHE" ]; then
    rm -f -- "$DASHBOARD_NEW_CACHE/"*
    rmdir -- "$DASHBOARD_NEW_CACHE" 2>/dev/null || :
    DASHBOARD_NEW_CACHE=""
  fi
}

dashboard_snapshot() {
  [ "$DASHBOARD_INSTALLED" = 1 ] || return 0
  DASHBOARD_OLD_TARGET="$(readlink -f -- "$DASHBOARD_CURRENT")" || return 1
  [ -f "$DASHBOARD_OLD_TARGET/dashboard" ] &&
    [ -f "$DASHBOARD_OLD_TARGET/broker/dashboard_broker.py" ] || return 1
  cp -a -- "$DASHBOARD_OLD_TARGET" "$SNAPSHOT_DIR/dashboard-old-pair" &&
    cp -a -- "$DASHBOARD_WEB_UNIT" "$SNAPSHOT_DIR/dashboard-web.service" &&
    cp -a -- "$DASHBOARD_BROKER_UNIT" "$SNAPSHOT_DIR/dashboard-broker.service" || return 1
  if systemctl is-active --quiet "$(basename "$DASHBOARD_WEB_UNIT")"; then
    DASHBOARD_WEB_WAS_ACTIVE=1
  fi
  if systemctl is-active --quiet "$(basename "$DASHBOARD_BROKER_UNIT")"; then
    DASHBOARD_BROKER_WAS_ACTIVE=1
  fi
}

dashboard_install_update() {
  [ "$DASHBOARD_INSTALLED" = 1 ] || return 0
  local arch next
  case "$(uname -m)" in
    x86_64) arch=amd64 ;;
    aarch64) arch=arm64 ;;
    *) return 1 ;;
  esac
  DASHBOARD_NEW_STAGE="$(mktemp -d "$DASHBOARD_RELEASES/.update.XXXXXXXX")" || return 1
  install -d -m 0755 "$DASHBOARD_NEW_STAGE/broker" &&
    install -m 0755 "$DASHBOARD_NEW_CACHE/dashboard-linux-$arch" \
      "$DASHBOARD_NEW_STAGE/dashboard" &&
    python3 -m zipfile -e "$DASHBOARD_NEW_CACHE/broker-$TARGET_TAG.zip" \
      "$DASHBOARD_NEW_STAGE/broker" || return 1
  chmod 0755 "$DASHBOARD_NEW_STAGE" "$DASHBOARD_NEW_STAGE/broker"
  chmod 0644 "$DASHBOARD_NEW_STAGE/broker/"*.py
  install -m 0644 "web/packaging/$(basename "$DASHBOARD_BROKER_UNIT")" \
    "$DASHBOARD_BROKER_UNIT" &&
    install -m 0644 "web/packaging/$(basename "$DASHBOARD_WEB_UNIT")" \
      "$DASHBOARD_WEB_UNIT" || return 1
  next="$(mktemp -d "$DASHBOARD_RELEASES/.next.XXXXXXXX")" || return 1
  ln -s -- "$DASHBOARD_NEW_STAGE" "$next/link" &&
    mv -Tf -- "$next/link" "$DASHBOARD_CURRENT" || return 1
  rmdir "$next" || return 1
  systemctl daemon-reload || return 1
  if [ "$DASHBOARD_BROKER_WAS_ACTIVE" = 1 ]; then
    systemctl restart "$(basename "$DASHBOARD_BROKER_UNIT")" || return 1
    systemctl is-active --quiet "$(basename "$DASHBOARD_BROKER_UNIT")" || return 1
  else
    systemctl stop "$(basename "$DASHBOARD_BROKER_UNIT")" || return 1
  fi
  if [ "$DASHBOARD_WEB_WAS_ACTIVE" = 1 ]; then
    systemctl restart "$(basename "$DASHBOARD_WEB_UNIT")" || return 1
    systemctl is-active --quiet "$(basename "$DASHBOARD_WEB_UNIT")" || return 1
  else
    systemctl stop "$(basename "$DASHBOARD_WEB_UNIT")" || return 1
  fi
  dashboard_remove_cache
}

dashboard_restore() {
  [ "$DASHBOARD_INSTALLED" = 1 ] || return 0
  local failed=0 previous="$DASHBOARD_OLD_TARGET" next
  if [ ! -d "$previous" ] && [ -d "$SNAPSHOT_DIR/dashboard-old-pair" ]; then
    previous="$(mktemp -d "$DASHBOARD_RELEASES/.restore.XXXXXXXX")" || failed=1
    if [ "$failed" = 0 ]; then
      rmdir "$previous"
      cp -a -- "$SNAPSHOT_DIR/dashboard-old-pair" "$previous" || failed=1
    fi
  fi
  if [ "$failed" = 0 ] && [ -d "$previous" ]; then
    next="$(mktemp -d "$DASHBOARD_RELEASES/.restore-link.XXXXXXXX")" || failed=1
    if [ "$failed" = 0 ]; then
      ln -s -- "$previous" "$next/link" &&
        mv -Tf -- "$next/link" "$DASHBOARD_CURRENT" || failed=1
      rmdir "$next" 2>/dev/null || :
    fi
  else
    failed=1
  fi
  cp -a -- "$SNAPSHOT_DIR/dashboard-web.service" "$DASHBOARD_WEB_UNIT" || failed=1
  cp -a -- "$SNAPSHOT_DIR/dashboard-broker.service" "$DASHBOARD_BROKER_UNIT" || failed=1
  systemctl daemon-reload || failed=1
  if [ "$failed" = 0 ]; then
    if [ "$DASHBOARD_BROKER_WAS_ACTIVE" = 1 ]; then
      systemctl restart "$(basename "$DASHBOARD_BROKER_UNIT")" || failed=1
      systemctl is-active --quiet "$(basename "$DASHBOARD_BROKER_UNIT")" || failed=1
    else
      systemctl stop "$(basename "$DASHBOARD_BROKER_UNIT")" || failed=1
    fi
    if [ "$DASHBOARD_WEB_WAS_ACTIVE" = 1 ]; then
      systemctl restart "$(basename "$DASHBOARD_WEB_UNIT")" || failed=1
      systemctl is-active --quiet "$(basename "$DASHBOARD_WEB_UNIT")" || failed=1
    else
      systemctl stop "$(basename "$DASHBOARD_WEB_UNIT")" || failed=1
    fi
  fi
  if [ "$failed" -ne 0 ]; then
    systemctl stop "$(basename "$DASHBOARD_WEB_UNIT")" \
      "$(basename "$DASHBOARD_BROKER_UNIT")" >/dev/null 2>&1 || :
    local state unit unsafe=0
    for unit in "$DASHBOARD_WEB_UNIT" "$DASHBOARD_BROKER_UNIT"; do
      state="$(systemctl show -p ActiveState --value "$(basename "$unit")" 2>/dev/null)" ||
        state=""
      case "$state" in
        inactive|failed) : ;;
        *) unsafe=1 ;;
      esac
    done
    if [ "$unsafe" = 1 ]; then
      echo "[-] Dashboard recovery failed; service state is unsafe. Manual recovery required. Snapshot: $SNAPSHOT_DIR" >&2
    else
      echo "[-] Dashboard recovery failed; web and broker stopped. Snapshot: $SNAPSHOT_DIR" >&2
    fi
  fi
  dashboard_remove_cache
  return "$failed"
}

dashboard_preflight() {
  local target="$1" tag arch pin name base
  if [ ! -e "$DASHBOARD_WEB_UNIT" ] && [ ! -e "$DASHBOARD_BROKER_UNIT" ] &&
     [ ! -e "$DASHBOARD_CURRENT" ] && [ ! -L "$DASHBOARD_CURRENT" ]; then
    return 0
  fi
  if [ ! -f "$DASHBOARD_WEB_UNIT" ] || [ ! -f "$DASHBOARD_BROKER_UNIT" ] ||
     [ ! -L "$DASHBOARD_CURRENT" ]; then
    echo "[-] Partial dashboard installation; refusing update until repaired." >&2
    return 1
  fi
  case "$(uname -m)" in
    x86_64) arch=amd64 ;;
    aarch64) arch=arm64 ;;
    *) echo "[-] No dashboard artifact for this architecture." >&2; return 1 ;;
  esac
  tag="$(tr -d '\r\n' < "$target/VERSION")" || return 1
  if [[ ! "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] ||
     [ "$tag" != "$TARGET_TAG" ]; then
    echo "[-] Target VERSION is not the requested release tag." >&2
    return 1
  fi
  pin="$target/web/packaging/release-pins/$tag.sha256"
  if [ ! -f "$pin" ] || [ ! -f "$target/web/packaging/verify.py" ]; then
    echo "[-] No trusted dashboard artifact pin in the target release." >&2
    return 1
  fi
  DASHBOARD_NEW_CACHE="$(mktemp -d "$BACKUP_ROOT/dashboard-download.XXXXXXXX")" || return 1
  base="https://github.com/alaa-mekibes/bouloulou/releases/download/$tag"
  if [ -n "${BOULOLOU_DASHBOARD_ARTIFACT_DIR:-}" ] &&
     [[ "$BOULOLOU_DASHBOARD_ARTIFACT_DIR" != /* ]]; then
    echo "[-] Staging artifact directory must be absolute." >&2
    return 1
  fi
  for name in manifest.json "dashboard-linux-$arch" "broker-$tag.zip"; do
    if [ -n "${BOULOLOU_DASHBOARD_ARTIFACT_DIR:-}" ]; then
      if ! cp -- "$BOULOLOU_DASHBOARD_ARTIFACT_DIR/$name" \
          "$DASHBOARD_NEW_CACHE/$name"; then
        echo "[-] Staging dashboard artifact copy failed before checkout." >&2
        return 1
      fi
    elif ! curl --fail --location --silent --show-error --proto '=https' \
        --proto-redir '=https' --max-redirs 5 --max-time 90 \
        --max-filesize 41943040 --output "$DASHBOARD_NEW_CACHE/$name" "$base/$name"; then
      echo "[-] Dashboard artifact download failed before checkout." >&2
      return 1
    fi
  done
  if ! python3 "$target/web/packaging/verify.py" verify "$tag" "$arch" "$pin" \
      "$DASHBOARD_NEW_CACHE"; then
    echo "[-] Dashboard artifact pair or protocol is incompatible." >&2
    return 1
  fi
  DASHBOARD_INSTALLED=1
}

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
  chmod +x scripts/*.sh bot/bouloulou.py 2>/dev/null || true
  chmod +x manager.sh setup_server.sh setup_docker.sh setup_bot.sh restart_bot.sh remove_bot.sh command.sh backup.sh update.sh bouloulou.py 2>/dev/null || true
}

snapshot_system_files() {
  SYSTEM_FILES=()
  local path
  for path in "$BLL_FILE" "$SERVICE_FILE"; do
    if [ -f "$path" ]; then
      cp -a -- "$path" "$SNAPSHOT_DIR/$(basename "$path")"
      SYSTEM_FILES+=("$path")
    fi
  done
  if crontab -l > "$SNAPSHOT_DIR/crontab" 2>/dev/null; then
    SYSTEM_FILES+=("CRONTAB")
  fi
}

restore_system_files() {
  local path failed=0
  for path in "${SYSTEM_FILES[@]:-}"; do
    if [ "$path" = "CRONTAB" ]; then
      crontab "$SNAPSHOT_DIR/crontab" || failed=1
    elif [ -n "$path" ] && [ -f "$SNAPSHOT_DIR/$(basename "$path")" ]; then
      cp -a -- "$SNAPSHOT_DIR/$(basename "$path")" "$path" || failed=1
    fi
  done
  systemctl daemon-reload || failed=1
  return "$failed"
}

migrate_layout() {
  local changed=0 current_crontab new_crontab
  if [ -f "$BLL_FILE" ] && grep -Fq 'exec ./manager.sh' "$BLL_FILE"; then
    sed -i 's|exec ./manager.sh|exec ./scripts/manager.sh|' "$BLL_FILE"
    chmod +x "$BLL_FILE"
    changed=1
  fi
  if [ -f "$SERVICE_FILE" ] && grep -Fq " $LEGACY_BOT_SCRIPT" "$SERVICE_FILE"; then
    sed -i "s| $LEGACY_BOT_SCRIPT| $NEW_BOT_SCRIPT|g" "$SERVICE_FILE"
    changed=1
  fi
  if current_crontab="$(crontab -l 2>/dev/null)" &&
     printf '%s\n' "$current_crontab" | grep -Fq "$LEGACY_BACKUP_SCRIPT"; then
    new_crontab="$(printf '%s\n' "$current_crontab" |
        sed "s|$LEGACY_BACKUP_SCRIPT|$NEW_BACKUP_SCRIPT|g" |
        awk '!($0 in seen) { seen[$0]=1; print }')"
    printf '%s\n' "$new_crontab" | crontab -
    changed=1
  fi
  if [ "$changed" -ne 0 ]; then
    echo "[+] Migrated bll, service, and cron paths to the new layout."
  fi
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
  restore_system_files || failed=1
  restore_executables
  dashboard_restore || failed=1
  if [ "$SERVICE_INSTALLED" = 1 ] && [ "$SERVICE_WAS_ACTIVE" = 1 ]; then
    systemctl daemon-reload || true
    if ! systemctl restart "$BOT_SERVICE"; then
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
  if ! dashboard_preflight "$temp"; then
    rm -rf -- "$temp"
    dashboard_remove_cache
    return 1
  fi
  rm -rf -- "$temp"
}

on_exit() {
  local status="$1"
  trap - EXIT INT TERM
  if [ "$status" -ne 0 ]; then
    rollback
  fi
  dashboard_remove_cache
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

if ! command -v flock >/dev/null 2>&1; then
  echo "[-] flock is required to prevent concurrent updates."
  exit 1
fi
exec {UPDATE_FD}> .git/bouloulou-update.lock
if ! flock -n "$UPDATE_FD"; then
  echo "[-] An update is already running."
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
  "player_names.json"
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
snapshot_system_files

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
if ! dashboard_snapshot; then
  echo "[-] Dashboard snapshot failed; the installed release is unchanged." >&2
  dashboard_remove_cache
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
NEW_VERSION="${NEW_VERSION%$'\r'}"
if [ "$NEW_VERSION" != "$TARGET_TAG" ]; then
  echo "[-] VERSION file (${NEW_VERSION:-missing}) does not match tag ${TARGET_TAG}."
  exit 1
fi

echo "[+] Restoring client-owned files..."
restore_files 1
restore_executables
migrate_layout

if [ "$SERVICE_INSTALLED" = 1 ] && [ "$SERVICE_WAS_ACTIVE" = 1 ]; then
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
  echo "[i] Bot service is absent or stopped; leaving it stopped."
fi

if ! dashboard_install_update; then
  echo "[-] Dashboard services did not become healthy after update." >&2
  exit 1
fi

trap - EXIT INT TERM
echo "=================================================="
echo "[✓] Bouloulou is now at ${NEW_VERSION}."
echo "    Snapshot: $SNAPSHOT_DIR"
echo "    Close this menu and run bll again to load the new menu code."
echo "    Release notes: https://github.com/alaa-mekibes/bouloulou/releases"
echo "=================================================="
}

main "$@"
