#!/bin/bash

# Ensure script is run with root privileges
if [ "$EUID" -ne 0 ]; then
  echo "Error: This script must be run as root (use sudo)." >&2
  exit 1
fi

TARGET_DIR="/root/bouloulou"
REPO_URL="https://github.com/alaa-mekibes/bouloulou.git"
RELEASE_TAG="v1.6.0"

if [ -e "$TARGET_DIR" ] || [ -L "$TARGET_DIR" ]; then
    echo "Error: $TARGET_DIR already exists. Use menu 7 in bll to update; the installer will not replace an existing install." >&2
    exit 1
fi

echo "Installing Bouloulou $RELEASE_TAG to $TARGET_DIR..."

set -e   # stop on any error, so failures aren't reported as success

if [ -f "scripts/manager.sh" ]; then
    mkdir -p "$TARGET_DIR"
    cp -a ./. "$TARGET_DIR/"      # includes hidden files
else
    git clone --branch "$RELEASE_TAG" "$REPO_URL" "$TARGET_DIR"
fi

# Verify the installed code matches this installer's release
INSTALLED_VERSION=$(cat "$TARGET_DIR/VERSION" 2>/dev/null || echo "unknown")
if [ "$INSTALLED_VERSION" != "$RELEASE_TAG" ]; then
    echo "Error: installer targets $RELEASE_TAG but installed VERSION is $INSTALLED_VERSION." >&2
    exit 1
fi

# Make scripts executable
chmod +x "$TARGET_DIR/scripts/manager.sh"
chmod +x "$TARGET_DIR/scripts/update.sh"

# Create the global 'bll' command
cat << 'EOF' > /usr/local/bin/bll
#!/bin/bash
cd /root/bouloulou
exec ./scripts/manager.sh "$@"
EOF

chmod +x /usr/local/bin/bll

echo "Installation completed successfully!"
echo "Installed version: $INSTALLED_VERSION"
echo "Type 'bll' from anywhere to run the tool."
