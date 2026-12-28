# AGENTS.md — Bouloulou

Fork of `wissam-al-kahwaji/shammat` into `alaa-mekibes/bouloulou`, evolving it with new features for the owner and anyone else using the system. The upstream name appears only in this attribution.

Bash manager + stdlib-only Python 3 Telegram bot around a Dockerized Minecraft server. No build system, package manifest, test suite, lint/CI config, or `opencode.json` exists here.

## Project identity and workflow

- Name is **Bouloulou** everywhere: code, docs, installed command `bll`, systemd service `bouloulou.service`, deployed paths, and bot messages. It comes from an Algerian bogeyman figure invoked to quiet children — not a typo. Do not reintroduce old-name identifiers.
- Plan a feature first, then build it.
- After every feature or change, offer the user the choice to commit or to commit and push. Wait for that choice; never push unprompted.
- Linux/Ubuntu server is the only target runtime, never Windows. This Windows 11 workspace is for authoring; the user tests on a second laptop running Ubuntu server. Do not add Windows compatibility or expect the scripts to run here.

## Execution model and hardcoded paths

- Everything assumes a **root install at `/root/bouloulou`**; server files at `/root/minecraft` (`docker-compose.yml`, `data/`), backups at `/root/backups`. Editing files in this repo does not affect a deployed install until they are copied there.
- `install.sh` has two modes: if `manager.sh` exists in the current directory it copies the **whole local tree (including hidden files)** into `/root/bouloulou`; otherwise it deletes `/root/bouloulou` and clones `https://github.com/alaa-mekibes/bouloulou.git`. Running it from this checkout deploys local, possibly uncommitted changes. It does not install `curl`, `git`, or `python3`.
- `manager.sh` is the interactive menu; `/usr/local/bin/bll` just `cd /root/bouloulou && exec ./manager.sh`. `bouloulou.py` runs separately as systemd service `bouloulou.service`. Most management scripts check `EUID == 0`; `backup.sh` and `command.sh` do not, and `setup_docker.sh` calls `sudo` itself.
- Minecraft is `itzg/minecraft-server:latest` via Docker Compose, container name `minecraft-server`, fixed TCP port **25565**. The bot and `command.sh` reach the game via `docker exec minecraft-server rcon-cli`.

## Language and data files

- `language/<code>/texts.json` and `responses.json` are **templates**, not runtime files. `setup_bot.sh` copies the chosen pair to `/root/bouloulou/`; the bot reads only those top-level copies, and re-running bot setup overwrites local edits.
- Add a language by creating a folder with both JSON files; the setup menu derives its language list from folder names under `/root/bouloulou/language`.
- Bot log parsing (join/leave/death/chat detection) uses English Minecraft log regexes; language files only change outgoing text.
- Runtime/secret files, not in git: `.telegram.env` (credentials, read at import — missing file or `BOT_TOKEN`/`CHAT_ID` prevents startup), top-level `texts.json`, `responses.json`, `stats.json`, `state.json`, `tg_offset`, `ambient_state.json`, `fake_players.json`, `backup.log`. Only `backup_players.json` is tracked.
- `texts.json`, `responses.json`, `fake_players.json`, and `backup_players.json` are re-read on mtime change, and bad JSON keeps the last good values. `responses.json` is also written back as shuffle-bag/usage state.
- The bot's `backup_running()` checks `/tmp/bouloulou_backup.lock`, while `backup.sh` locks `/tmp/mc_backup.lock`; the two do not coordinate.

## Backups

- `backup.sh` requires `7z` (`p7zip-full`) and sources `.telegram.env`. `--now` skips the 15-minute warning. It stops the container (120s save timeout), snapshots, restarts, then creates 45 MB split 7z archives in `/root/backups/minecraft_<date>/`, keeps 5, and uploads parts to Telegram.
- Cron `0 7 * * *` is added by `setup_bot.sh` and removed by `remove_bot.sh`. Restore via `manager.sh` runs `rm -rf /root/minecraft` before extracting.

## Verification

- No test or lint runner exists. Verify statically: `bash -n` on changed `.sh` files, compile `bouloulou.py`, and `py -3 -m json.tool` for JSON changes here (`python3 -m json.tool` on Ubuntu). `README.md` and `README.ar.md` are the English and Arabic user manuals.

## Manual version and release workflow

- Only prepare a release when the owner explicitly requests one. For every stable version, use a matching `vMAJOR.MINOR.PATCH` value in `VERSION`, `install.sh` (`RELEASE_TAG`), and the pinned installer links in both READMEs. Write the user-facing changes in `docs/releases/<version>.md`. Keep the existing tag-based updater: a GitHub Release is published **from the same tag**, not instead of it. Never reuse or move an existing tag.
- Verify the change locally, check `git status` and `git diff --check`, and stage only the intended paths. Ensure the target tag does not already exist, and confirm `main` is up to date with `origin/main` before publishing.
- After the owner has authorized commit and push, run the following on `main` with only the intended changes (replace `<version>` and the commit message). Push the commit before the annotated tag, then publish the release with the tracked notes:

  ```bash
  git add AGENTS.md VERSION install.sh setup_server.sh README.md README.ar.md docs/assets/bouloulou.png docs/releases/<version>.md
  git commit -m "chore: prepare <version> release"
  git tag -a <version> -m "Bouloulou <version>"
  git push origin main
  git push origin <version>
  gh release create <version> --verify-tag --title "Bouloulou <version>" --notes-file docs/releases/<version>.md
  gh release view <version>
  ```

- Adapt the staged file list to the actual change; never include runtime data or credentials. If a push or release step fails, stop and report which steps completed rather than recreating or moving the tag.
