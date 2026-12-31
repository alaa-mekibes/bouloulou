<p align="center">
  <img src="docs/assets/bouloulou.png" alt="Bouloulou sheep logo" width="180">
</p>

<h1 align="center">Bouloulou</h1>

<p align="center">
  Your Minecraft server, your rules.<br>
  Deploy. Manage. Automate.
</p>

<p align="center">
  <a href="https://github.com/alaa-mekibes/bouloulou/releases"><img src="https://img.shields.io/github/v/release/alaa-mekibes/bouloulou?label=release" alt="Latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/alaa-mekibes/bouloulou" alt="MIT license"></a>
  <a href="https://github.com/alaa-mekibes/bouloulou/stargazers"><img src="https://img.shields.io/github/stars/alaa-mekibes/bouloulou" alt="GitHub stars"></a>
</p>

<p align="center">Linux · Docker · Python · Bash · Telegram</p>

<p align="center">
  <a href="#installation">Installation</a> · <a href="#features">Features</a> · <a href="#documentation">Documentation</a> · <a href="README.ar.md">العربية</a>
</p>

Bouloulou is a terminal menu for setting up and managing a Minecraft server on an Ubuntu-based VPS. The optional Telegram bot adds player notifications, stats, chat, and backups.

## Installation

You need an Ubuntu-based server with root or `sudo` access. Install `curl`, `git`, and `python3` first. Install `p7zip-full` if you want local backups:

```bash
sudo apt update
sudo apt install -y curl git python3
# Optional: required when taking backups
sudo apt install python3 p7zip-full
```

Review the [installer](scripts/install.sh) before running it as root. On the server:

```bash
curl -fsSLo bouloulou-install.sh https://raw.githubusercontent.com/alaa-mekibes/bouloulou/v1.6.3/scripts/install.sh && sudo bash bouloulou-install.sh
sudo bll
```

In the menu, choose **5 → 1** to set up Minecraft. Allow **TCP 25565** in your VPS provider's firewall; players connect to `YOUR_VPS_IP` (or `YOUR_VPS_IP:25565`).

> Already installed? The installer refuses to replace `/root/bouloulou`. Use **menu 7** to update or roll back. Back up your configuration before reinstalling.

## Features

- Set up Vanilla, Fabric, Forge, NeoForge, or Paper; choose the game version, world, and memory.
- Start, stop, restart, inspect logs, and send commands from the `bll` menu.
- Add an optional Telegram bot for game events, chat, player stats, and admin commands.
- Add an optional, loopback-only web dashboard for server status, logs, console, players, backups, Telegram bot management, and existing-server settings. It does not require the Telegram bot.
- Schedule or request local backups, receive Telegram completion notices, and restore a saved world.

## Documentation

| Task | Where to start |
| --- | --- |
| Manage the server | Run `sudo bll`; use **menu 1** for power and logs, **menu 2** for the console. New servers never idle-pause when empty; existing servers using the default 60-second pause are changed to `-1` and notified to restart the server. |
| Set up the Telegram bot | Use **menu 4**. Have a BotFather token and one channel/group chat ID ready (used for both bot messages and backups). Only verified group admins (or direct posts in the configured channel) can request or cancel Telegram backups. The bot may need group admin access to check membership. Bot and server setup also ask whether to start automatically on boot. |
| Manage in-game `!backup` | Bot setup asks who may run `!backup`; new installs are restricted by default, never open to everyone silently. Use **menu 6** later to add/remove named players or choose everyone/nobody. Telegram backup authorization is checked separately. |
| Filter fake players | Use **menu 8** to view, add, or remove exact names, prefixes, suffixes, and regex rules. Changes reload automatically. |
| Use the optional dashboard | Once the tagged release has published verified dashboard artifacts, use **menu 9** to install or manage it. Follow the [dashboard guide](docs/releases/v1.6.3.md#optional-dashboard-and-ssh-access) to connect through an SSH tunnel. |
| Back up or restore | Use **menu 3**. Option 3 sets a daily/weekly/monthly/never backup schedule without requiring `7z` up front; new installs default to daily at 07:00, and rerunning bot setup preserves the existing schedule, including disabled. Backup requests show how to install `p7zip-full` if missing; scheduled backups need it too. Each backup is one **unencrypted** `.7z` file in `/root/backups`; Telegram receives only a completion notice with its filename, not the archive. The restore supports only single `.7z` files. Older encrypted and split backups are left untouched on disk but cannot be restored with this version. |
| Update or roll back | Use **menu 7** to select a release tag. See the [v1.6.3 guide](docs/releases/v1.6.3.md) or [releases](https://github.com/alaa-mekibes/bouloulou/releases). |
| Change bot language | Choose English or Arabic during bot setup; templates are in [`language/`](language/). |

**Protect local archives:** They are unencrypted and may contain credentials in `server.properties`; restrict access and keep a separate offline copy. Keep the old encryption key if you may need an older encrypted backup through a previous release; this upgrade does not delete it or old backups. **Before restoring:** menu 3 checks and extracts the backup into a separate temporary directory before asking for final confirmation and replacing `/root/minecraft`. Offline/cracked mode disables Minecraft account authentication, so use it only if you understand the risk. Keep `.telegram.env` and your Telegram bot token private.

Minecraft runs in Docker under `/root/minecraft`; Bouloulou and its bot configuration live under `/root/bouloulou`. The project uses the [MIT License](LICENSE) and is a fork of [wissam-al-kahwaji/shammat](https://github.com/wissam-al-kahwaji/shammat).
