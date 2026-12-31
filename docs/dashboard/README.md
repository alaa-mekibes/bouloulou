# Optional web dashboard (M1)

The dashboard adds a browser view of the real Minecraft server state, logs, console, players, backups, Telegram bot controls, and a small allowlist of existing-server settings. It does not replace `bll`. The Telegram bot is optional and has separate credentials. Dashboard controls are unavailable when its restricted broker cannot reach the server.

**Release status:** v1.6.0 includes the optional dashboard through menu 9. Installation still refuses until the tagged release has matching Linux amd64/arm64 binaries and broker bundle artifacts published together with the trusted manifest digest in the release tree. An uncommitted development build is not a released installation. Do not make up a pin or bypass verification to install it.

## What is installed

| Choice | What runs |
| --- | --- |
| CLI only | `bll` and the Minecraft server. No dashboard artifact is downloaded. |
| CLI + Telegram bot | The CLI, server, and bot. No dashboard artifact is downloaded. |
| CLI + dashboard | The CLI, server, unprivileged dashboard web service, and restricted root broker. No bot token or chat ID is required. |
| CLI + bot + dashboard | Both optional services run independently alongside the CLI and server. Removing the dashboard does not remove the bot or Minecraft. |

The release pair contains Linux amd64 and arm64 Go binaries plus the matching Python broker bundle. The installer downloads only the pair for the server architecture over HTTPS, checks the release-tagged manifest digest and both component checksums, and rejects mismatched protocol versions before changing services. Go and Node are not needed on the installed server. Unsupported architectures are refused.

## Install and access

When the release is available and installed under `/root/bouloulou`, run `sudo bll` on the Ubuntu server and choose **9 → 2**. Set an administrator password at the prompt; it is read from standard input, not passed as a command argument. **9 → 1** reports dashboard and broker service states; **9 → 3/4/5** starts, stops, or restarts them; **9 → 6** changes the loopback port. The default web listener is `127.0.0.1:8787`. Do not open port 8787 in the firewall or bind the dashboard to a public interface.

On your own laptop, keep this tunnel open (replace the SSH destination):

```bash
ssh -N -L 8787:127.0.0.1:8787 alaa@YOUR_SERVER_IP
```

Then visit `http://localhost:8787/login` on that laptop. The URL is **localhost on your laptop**, not `YOUR_SERVER_IP:8787`. If you changed the dashboard port, replace both occurrences of `8787` in the tunnel and URL. The SSH connection protects traffic between your laptop and the server. Public plain HTTP would expose administrator credentials and session cookies; do not forward the dashboard through a public HTTP proxy.

Server shows actual status, resource readings, recent logs, and guarded power controls. Logs and live log/metric streams are read-only. Console sends one validated RCON command at a time; Players lists online players and statistics and supports whitelist, kick, and ban actions. Backups can create, inventory, schedule, validate and confirm a restore, or delete one supported archive. Bot manages an installed Telegram bot without revealing its token and includes backup permissions and fake-player rules. Settings edits a fixed allowlist of Minecraft properties with preview, version check, and atomic apply; updates remain in `bll`. Account includes password change, logout, and dark/light/system theme preferences. If the broker or Docker is unavailable, the interface reports that rather than showing invented statistics.

## Account and data retention

**9 → 7** resets the dashboard password and revokes existing sessions; sign in again with the new password. Password changes in Account also require a new login. **9 → 8** asks before uninstalling; by default it keeps `/var/lib/bouloulou-dashboard/admin.db` for a later reinstall, including stored sessions. Choose the separate database-deletion confirmation only if you intend to erase that account state. Stop both services or reset the password if you need to invalidate prior browser sessions. Uninstall leaves Minecraft, the bot, and their data untouched.

The web service runs as `bouloulou-dashboard` with a private SQLite state directory. A separate root broker exposes only approved server status, recent logs, and power operations over `/run/bouloulou-dashboard/broker.sock`; it checks the connecting service identity. The dashboard never needs `.telegram.env` or the bot's chat credentials. Keep the account database and broker socket private, and check both units before diagnosing browser errors:

```bash
sudo systemctl status bouloulou-dashboard.service bouloulou-dashboard-broker.service
sudo bll
```

Use **9 → 1** in `bll` for the installed port and tunnel reminder. Do not paste passwords or tokens into support logs.

## Optional HTTPS reverse proxy

SSH tunneling is the default. If you operate a reverse proxy, terminate HTTPS there, restrict who can reach it, and keep the dashboard's upstream bound to loopback. Explicitly configure the web service with `--https`, `--external-origin https://YOUR_DASHBOARD_HOST`, and at least one `--trusted-proxy` address or CIDR for the *actual proxy*. Do not put a proxy address supplied by the browser in the trusted list. The default systemd unit has no HTTPS override; an operator must deliberately configure and test one. Forwarded headers alone do not enable HTTPS mode. With the explicit configuration, cookies are marked Secure and mutating requests are checked against the configured origin. Never expose the loopback upstream directly to the Internet.

## Updates, rollback, and recovery

The `bll` updater checks the target release's manifest and compatible web/broker pair **before** switching the installed checkout. For an installed dashboard it updates the binary, broker bundle, and both units as one pair; if activation fails, it restores the previous pair and service states or stops both dashboard services and reports recovery. It does not replace the SQLite account database, Minecraft files, or bot settings. CLI-only updates do not fetch dashboard artifacts. A missing trusted pin, unsupported architecture, failed checksum, or mismatched protocol stops the dashboard update instead of mixing versions.

Release maintainers build both architectures and the broker from the same source with `web/packaging/build.py` and verify the output with `web/packaging/verify.py`. A build is not a release: the manifest digest must be pinned in the tagged source tree, the corresponding pair must be published, and staging CI plus Ubuntu acceptance must pass before a public release. The manual artifact workflow does not publish assets or change the installer version.

## Ubuntu acceptance checklist

Run these checks on a **test install** after a trusted release is available, with a human entering `sudo` credentials locally. Do not run an unpinned development artifact as root:

- [ ] Install from menu 9 and confirm both units active, the socket reachable only by the dashboard service identity, and the database private to that identity.
- [ ] Open the SSH tunnel; sign in, sign out, and confirm login errors do not reveal account existence.
- [ ] With Minecraft running: verify real status and logs; Stop confirmation, then Start, then Restart, checking actual container state and busy/error feedback after each action.
- [ ] With Docker or the broker unavailable: verify honest unavailable/error states and disabled power controls. Restart the broker and check recovery.
- [ ] Change/reset the password; verify old sessions no longer authorize actions.
- [ ] Check desktop and phone widths, keyboard Tab/Enter/Escape and focus return for confirmation dialogs, dark/light/system themes and OS theme changes, color contrast, console/CSP errors, and no horizontal overflow.
- [ ] Update from a working tag and exercise isolated failed-service rollback; verify the prior pair or a stopped dashboard, while the CLI, bot, world, and account database remain intact.
- [ ] Uninstall once retaining the database; reinstall and then test the separate delete-database confirmation only on disposable test state.

Until privileged acceptance has been run, these are checks to perform, not claims that real-server installation or update succeeded.
