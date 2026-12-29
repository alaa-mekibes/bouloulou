# Staging release workflow design

## Goal

Test the exact commit intended for a public Bouloulou release on the maintainer's Ubuntu server before publishing it on GitHub. Keep the existing tag-based updater and all published tags immutable. This workflow is for the maintainer; ordinary installs continue to use GitHub.

## Remotes and release sequence

- The Windows checkout keeps `origin` pointing to the public GitHub repository and adds `staging` pointing to the new private GitHub repository `git@github.com:alaa-mekibes/bouloulou-staging.git`. Create it as private and verify its visibility before any push. Only the Ubuntu **test** installation changes its `origin` to staging using a read-only deploy key whose private part stays on the server; the assistant does not make that live change.
- Prepare `v1.4.0` as a normal stable release commit: matching `VERSION`, `install.sh` `RELEASE_TAG`, both pinned README installer links and release-notes links, and `docs/releases/v1.4.0.md`. Include the already committed updater-safety work. Update `AGENTS.md` with the maintainer workflow and the do-not-move/do-not-push-all-tags rules.
- First push `main` alone to private GitHub staging. Wait for the staging GitHub Actions `main` run on that exact commit to pass. Only then create an annotated `v1.4.0` tag on that tested commit and push **that tag only** to staging, then verify tag CI. Do not push `main` or tags to the public GitHub `origin` at this stage.
- The maintainer points the test server's installed repo `origin` at private staging with a read-only deploy key, applies the old-updater file-mode workaround if needed, then uses `bll` menu 7 to install `v1.4.0` and checks version, bot service health, and preserved client data. On that installed v1.4.0 checkout, run its updater integration tests in isolated temporary repositories to exercise both a successful update and a bot-failure rollback **starting with the v1.4.0 updater**; these tests must not alter the installed Minecraft world or switch the installed repo to an intentionally broken tag.
- Only after the maintainer confirms the server test, verify the candidate tag and current `main` point to the same commit, then push `main` and the single tested tag to GitHub, publish the GitHub Release from that tag with the tracked release notes, and verify it. No `--tags` push to GitHub.
- If a staging test fails, leave the failed tag on staging, make a fix and a new commit, increment to a fresh unused version (for example `v1.4.1`), run CI on staging `main` again, and tag only after CI passes. Never move or delete a tag, and never push a failed tag to public `origin`.

## CI and line endings

- Add `.gitattributes` with `*.sh text eol=lf` so shell scripts check out with LF on Ubuntu and in Windows authoring workflows.
- Use one GitHub Actions workflow for both private staging and public origin, on `main` and release-tag pushes, using an Ubuntu runner. It runs all Python unittests, shell syntax checks for the project's scripts, and Python compilation without deployment or secrets. The staging branch run gates creating a candidate tag; the tag run also verifies that the tag agrees with `VERSION`. The public run is a post-promotion safeguard.
- CI runs tests without configuring the real Telegram bot, Docker Minecraft server, or production credentials. Integration tests use temporary Git repositories and a fake service command. The installed v1.4.0 checkout can run the same tests on the Ubuntu test server without changing `/root/minecraft` or the live installed files.

## Error handling and verification

- Before each push, inspect the exact commits, remote, and refs; do not push on an unexpected remote state or after a CI failure. Verify that the private GitHub staging repo is empty before seeding its `main`; push only tags needed for the tested update, one at a time. The previous GitLab repository remains untouched.
- Verify the line-ending rule against checked-out `.sh` files, run the entire local test suite and syntax/compile checks, check `git diff --check`, and verify no runtime secrets or data files were staged.
- Document the exact test-server commands for setting up a read-only deploy key and switching its `origin` to private staging and checking it, the old updater's `core.fileMode=false` workaround, menu 7 testing, the isolated rollback test command, and a way to restore the server's public GitHub remote if the maintainer chooses.
- Do not touch the test server from this session, push to public GitHub `origin`, or publish a public GitHub Release without the maintainer's later explicit confirmation.
