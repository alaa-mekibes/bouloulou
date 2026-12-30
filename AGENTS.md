# AGENTS.md — Bouloulou

Fork of `wissam-al-kahwaji/shammat` into `alaa-mekibes/bouloulou`, evolving it with new features for the owner and anyone else using the system. The upstream name appears only in this attribution.

Bash manager + stdlib-only Python 3 Telegram bot around a Dockerized Minecraft server. No build system, package manifest, or `opencode.json` exists here; tests and CI run the stdlib unittest suite.

## Project identity and workflow

- Name is **Bouloulou** everywhere: code, docs, installed command `bll`, systemd service `bouloulou.service`, deployed paths, and bot messages. It comes from an Algerian bogeyman figure invoked to quiet children — not a typo. Do not reintroduce old-name identifiers.
- Plan a feature first, then build it.
- After every feature or change, offer the user the choice to commit or to commit and push. Wait for that choice; never push unprompted.
- Linux/Ubuntu server is the only target runtime, never Windows. This Windows 11 workspace is for authoring; the user tests on a second laptop running Ubuntu server. Do not add Windows compatibility or expect the scripts to run here.

## Execution model and hardcoded paths

- Everything assumes a **root install at `/root/bouloulou`**; server files at `/root/minecraft` (`docker-compose.yml`, `data/`), backups at `/root/backups`. Editing files in this repo does not affect a deployed install until they are copied there.
- `scripts/install.sh` refuses to run if `/root/bouloulou` already exists; for a fresh install it copies the **whole local tree (including hidden files)** if `scripts/manager.sh` exists in the current directory, otherwise it clones the pinned GitHub tag. Running it from this checkout deploys local, possibly uncommitted changes. It does not install `curl`, `git`, or `python3`.
- Shell scripts live in `scripts/` and bot Python modules in `bot/`. `scripts/manager.sh` is the interactive menu; `/usr/local/bin/bll` runs `cd /root/bouloulou && exec ./scripts/manager.sh`. `bot/bouloulou.py` runs separately as systemd service `bouloulou.service`. Root compatibility shims (`manager.sh`, `update.sh`, `backup.sh`, `bouloulou.py`) keep older `bll`, service, and cron paths working after upgrade; `scripts/update.sh` migrates those system paths on subsequent updates. Most scripts in `scripts/` check `EUID == 0`; `backup.sh` and `command.sh` do not, and `setup_docker.sh` calls `sudo` itself.
- Minecraft is `itzg/minecraft-server:latest` via Docker Compose, container name `minecraft-server`, fixed TCP port **25565**. The bot and `command.sh` reach the game via `docker exec minecraft-server rcon-cli`.

## Language and data files

- `language/<code>/texts.json` and `responses.json` are **templates**, not runtime files. `scripts/setup_bot.sh` copies the chosen pair to `/root/bouloulou/`; the bot reads only those top-level copies, and re-running bot setup overwrites local edits.
- Add a language by creating a folder with both JSON files; the setup menu derives its language list from folder names under `/root/bouloulou/language`.
- Bot log parsing (join/leave/death/chat detection) uses English Minecraft log regexes; language files only change outgoing text.
- Runtime/secret files, not in git: `.telegram.env` (credentials, read at import — missing file or `BOT_TOKEN`/`CHAT_ID` prevents startup), top-level `texts.json`, `responses.json`, `stats.json`, `state.json`, `tg_offset`, `ambient_state.json`, `fake_players.json`, `backup_players.json`, `player_names.json`, `backup.log`.
- `texts.json`, `responses.json`, `fake_players.json`, and `backup_players.json` are re-read on mtime change, and bad JSON keeps the last good values. `responses.json` is also written back as shuffle-bag/usage state.
- Both the bot's `backup_running()` and `scripts/backup.sh` share `/tmp/mc_backup.lock`.

## Backups

- `scripts/backup.sh` requires `7z` (`p7zip-full`); it reads Telegram notification credentials from `.telegram.env` without sourcing them. `--now` skips the 900-second warning. It preserves the container's previous state, snapshots, then creates one unencrypted `.7z` archive in `/root/backups/minecraft_<date>/`, keeps 5 new-format backups without deleting older formats, and sends only a Telegram filename notification (no archive upload).
- `scripts/backup_schedule.sh` manages the backup cron job from menu 3 (`show`, `init`, `set`); `scripts/setup_bot.sh` initializes daily 07:00 only for fresh installs and preserves an existing schedule, including disabled, on reconfiguration. `scripts/remove_bot.sh` removes the cron job. `scripts/restore_backup.sh` validates/extracts only single unencrypted `.7z` archives in a temporary directory before replacing `/root/minecraft`. Historical encrypted/split backups and keys remain on disk but are unsupported by this restore.
- `scripts/setup_server.sh` sets `PAUSE_WHEN_EMPTY_SECONDS: "-1"` for new servers. `bot/server_settings.py` changes only an existing `pause-when-empty-seconds=60` to `-1` and leaves missing, symlinked, custom, or duplicate settings untouched; the manager prints a restart notice after changing it.

## Verification

- Run `python3 -B -m unittest discover -s tests -q` on Ubuntu (`py -3 -m unittest discover -s tests -q` here), `bash -n` on `.sh` files, compile `.py` files, and `py -3 -m json.tool` for changed JSON here (`python3 -m json.tool` on Ubuntu). `README.md` and `README.ar.md` are the English and Arabic user manuals.

## Release workflow (maintainer)

- Remotes: `staging` = private GitHub test repo (`git@github.com:alaa-mekibes/bouloulou-staging.git`), `origin` = public GitHub repo. On the Ubuntu **test server only**, the installed checkout may set its `origin` to staging via a read-only deploy key for menu 7 testing. Never commit or share the private key.
- Only prepare a release when the owner explicitly requests one. Set `VERSION` and `RELEASE_TAG` (`scripts/install.sh`) to the new `vMAJOR.MINOR.PATCH` version; update the pinned links in both READMEs and write `docs/releases/<version>.md`. Version numbers must increase, but need not be consecutive. Keep the tag-based updater.
- Before any push, verify tests and syntax, inspect `git status`, `git diff --check`, intended staged paths and remote refs; never stage runtime data or credentials. Confirm local `main` includes `origin/main`.
- Push `main` to `staging` first, then wait for GitHub Actions on that exact commit to pass in the private repo. Only then create an annotated tag and push **that single tag** to `staging`; verify its tag CI too. Do not push all tags.
- Have the maintainer test the tagged update on the Ubuntu test server (`bll`, menu 7), bot health and preserved files. Test the updater from that installed version using isolated test repositories, including a failed-service rollback; do not switch the installed repo to a deliberately broken tag.
- Only after the maintainer's explicit confirmation, verify that `main` and the tested tag identify the same commit; push `main` to `origin`, then push that same tag to `origin` one at a time, never `--tags`. Publish and verify the GitHub Release **from that tag** with the tracked release notes.
- If staging CI or server testing fails, fix it, choose a fresh higher version and repeat. Never move or reuse tags. Never push a failed tag to `origin` or delete it to reuse the name. If a push or release step fails, stop and report which steps completed rather than recreating or moving the tag.
