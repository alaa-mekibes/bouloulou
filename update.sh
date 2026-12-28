#!/bin/bash
set -euo pipefail

REPO_DIR="/root/bouloulou"
BACKUP_ROOT="/root/bouloulou-backups"
BOT_SERVICE="bouloulou.service"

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
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
SNAPSHOT_DIR="${BACKUP_ROOT}/${TIMESTAMP}"
mkdir -p "$SNAPSHOT_DIR"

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
echo "[+] Snapshotting client-owned files to $SNAPSHOT_DIR"
for f in "${USER_FILES[@]}"; do
  if [ -e "$f" ]; then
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

echo "[+] Checking out ${TARGET_TAG}..."
if ! git -c core.fileMode=false checkout --detach "$TARGET_TAG"; then
  echo "[-] Checkout failed. Restoring client-owned files from snapshot..."
  for f in "${PRESENT_FILES[@]}"; do cp -a "$SNAPSHOT_DIR/$f" "$f"; done
  exit 1
fi

NEW_VERSION=$(cat VERSION 2>/dev/null || true)
if [ "$NEW_VERSION" != "$TARGET_TAG" ]; then
  echo "[-] VERSION file (${NEW_VERSION:-missing}) does not match tag ${TARGET_TAG}. Rolling back."
  git -c core.fileMode=false checkout --detach "$OLD_REF" >/dev/null 2>&1 || true
  for f in "${PRESENT_FILES[@]}"; do cp -a "$SNAPSHOT_DIR/$f" "$f"; done
  exit 1
fi

echo "[+] Verifying client-owned files..."
for f in "${PRESENT_FILES[@]}"; do
  if [ ! -e "$f" ]; then
    echo "    restored: $f"
    cp -a "$SNAPSHOT_DIR/$f" "$f"
  fi
done

# texts.json is client-owned, so new release keys must be added without
# overwriting local edits. Pick the template closest to the installed language.
if command -v python3 >/dev/null 2>&1 && [ -f texts.json ]; then
  echo "[+] Checking texts.json for new language keys..."
  python3 - <<'PY'
import glob
import json
import os

base = "/root/bouloulou"
path = os.path.join(base, "texts.json")
try:
    with open(path, encoding="utf-8") as f:
        current = json.load(f)
except Exception:
    raise SystemExit(0)
if not isinstance(current, dict):
    raise SystemExit(0)

best = None
for template in sorted(glob.glob(os.path.join(base, "language", "*", "texts.json"))):
    try:
        with open(template, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        continue
    if not isinstance(data, dict):
        continue
    score = sum(1 for k, v in data.items() if k in current and current[k] == v)
    if best is None or score > best[0]:
        best = (score, data)

if best is None:
    raise SystemExit(0)

added = 0
for key, value in best[1].items():
    if key not in current:
        current[key] = value
        added += 1

if added:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(current, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    print(f"    added {added} new text key(s)")
PY
fi

chmod +x manager.sh setup_server.sh setup_docker.sh setup_bot.sh restart_bot.sh remove_bot.sh command.sh backup.sh update.sh 2>/dev/null || true
chmod +x bouloulou.py 2>/dev/null || true

if systemctl cat "$BOT_SERVICE" >/dev/null 2>&1; then
  echo "[+] Reloading systemd and restarting $BOT_SERVICE..."
  systemctl daemon-reload
  systemctl restart "$BOT_SERVICE" || echo "[-] Bot restart failed; check: systemctl status $BOT_SERVICE"
else
  echo "[i] Bot service is not installed; skipping service restart."
fi

echo "=================================================="
echo "[✓] Bouloulou is now at ${NEW_VERSION}."
echo "    Snapshot: $SNAPSHOT_DIR"
echo "    Release notes: https://github.com/alaa-mekibes/bouloulou/releases"
echo "=================================================="
