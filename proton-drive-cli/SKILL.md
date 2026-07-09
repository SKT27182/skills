---
name: proton-drive-cli
description: Operates on Proton Drive using the official proton-drive CLI only (auth, list, upload, download, trash, sharing, --json). Use when automating Proton Drive, building sync scripts, troubleshooting proton-drive commands, multi-account cache isolation, or working in a ProtonDrive sync project.
disable-model-invocation: true
---

# Proton Drive CLI

Official CLI for Proton Drive — **one-shot commands**, not a background sync engine. Built on the [Drive SDK](https://github.com/ProtonDriveApps/sdk); complements (does not replace) the desktop app.

## Hard rules

1. **Use only the official `proton-drive` binary** — no rclone wrappers, no direct Proton API calls, no SDK imports in user scripts unless explicitly requested.
2. **Remote paths are POSIX** — always `/my-files/...`, never OS-native separators.
3. **Multi-account** — native switching is not available yet; isolate each account with `PROTON_DRIVE_CACHE_DIR`.
4. **Fair use** — upload/download only changed paths; avoid full-tree re-transfer every cycle.
5. **Linux auth** — requires libsecret + Keyring/KWallet; login is browser-based (`auth login`), never password-on-CLI.

## Install & verify

Download: [proton.me/download/drive/cli](https://proton.me/download/drive/cli/index.html)

```bash
chmod +x proton-drive
PROTON_DRIVE_CACHE_DIR=/path/to/cache ./proton-drive version
./proton-drive auth login   # browser; keep terminal open
```

In a ProtonDrive sync companion repo: `./scripts/install-proton-cli.sh` installs to `bin/proton-drive` and creates `.venv` via `uv`.

## Essential commands

| Task | Command |
|------|---------|
| List folder | `proton-drive filesystem list /my-files [--json]` |
| Node metadata | `proton-drive filesystem info /my-files/file [--json]` |
| Download | `proton-drive filesystem download /remote/path... ./local-dir --file-conflict-strategy replace --folder-conflict-strategy merge` |
| Upload | `proton-drive filesystem upload ./local path /my-files/parent [--conflict-strategy skip\|merge\|replace]` |
| Trash (cloud) | `proton-drive filesystem trash /my-files/path...` |
| Permanent delete | `proton-drive filesystem delete /trash/item` (trash only) |
| Logout | `proton-drive auth logout` |
| Help | `proton-drive help` / `proton-drive filesystem upload --help` |

Use **`--json`** (`-j`) for scripting. List output is a JSON **array** of node objects.

## Remote path roots

| Path | Meaning |
|------|---------|
| `/my-files` | User's My Files root (default sync target) |
| `/devices` | Devices |
| `/shared-with-me` | Shared with me |
| `/shared-by-me` | Shared by me |
| `/trash` | Trash |

List children by path: `filesystem list /my-files/Reports`. There is **no recursive list** — walk folders with repeated `list` calls.

## Environment & storage

| Variable | Purpose |
|----------|---------|
| `PROTON_DRIVE_CACHE_DIR` | Override cache, app data, and logs (required per-account isolation) |
| `PROTON_DRIVE_LOG_LEVEL` | `DEBUG` \| `INFO` \| `WARNING` \| `ERROR` |

Default Linux paths (when override unset): `~/.cache/proton-drive-cli`, `~/.local/share/proton-drive-cli`, `~/.local/state/proton-drive-cli`. Credentials in OS secret store (`ch.proton.drive/drive-sdk-cli`).

## Automation patterns

### Change detection (no built-in sync)

The CLI has **no watch/sync command**. To mirror Drive:

1. Recursively `filesystem list --json` from `/my-files`
2. Compare snapshots (uid, sha1, size, modificationTime per file)
3. `filesystem download` only changed remote paths
4. Remove local files whose remote paths disappeared

A companion sync repo typically implements this in `scripts/proton-sync.sh` + `scripts/lib/sync_core.py`.

### Upload conflict strategies

`--conflict-strategy` / `--file-conflict-strategy` / `--folder-conflict-strategy`:

- `skip` — leave existing remote file
- `merge` — new revision on existing file (**modifies cloud**)
- `replace` — trash existing then upload (**modifies cloud**)
- `keep-both` — rename duplicate

Without flags, upload/download **prompt interactively** (unsuitable for unattended scripts — always pass strategies + `--json` disables prompts but errors on conflict).

### Multi-account

```bash
PROTON_DRIVE_CACHE_DIR=accounts/alice@pm.me/.proton-data ./bin/proton-drive auth login
PROTON_DRIVE_CACHE_DIR=accounts/bob@pm.me/.proton-data ./bin/proton-drive auth login
```

Never share one cache dir between accounts.

## Limitations to remember

- **Not real-time sync** — polling or scheduled jobs only
- **Proton Docs/Sheets** — download skips them (CLI limitation)
- **Listing cost** — every check walks the folder tree via API
- **2FA** — must work through browser login flow
- **Bidirectional cloud writes** — trash/upload merge/delete mutate cloud; gate with user confirmation in sync projects (`scripts/lib/auth-guard.sh`)

## Companion sync repo quick map

When working in a ProtonDrive sync project:

| Script | Role |
|--------|------|
| `scripts/add-account.sh` | Login + initial `/my-files` download + state seed |
| `scripts/proton-sync.sh once` | One list/diff/download cycle |
| `scripts/proton-sync.sh run` | Loop every `poll_interval_sec` (default 5) |
| `config/accounts.yaml` | Per-account `mode`, paths, poll interval |
| `state/<id>.json` | Last remote snapshot |

Modes: `cloud-to-local` (default) | `bidirectional` (upload + sudo-gated cloud delete/modify).

## When user asks about sync duration

`once` with **no remote changes** still lists the full `/my-files` tree (one API call per folder). Duration scales with **folder/file count**, not total bytes. No re-download if diff is empty.

## Additional reference

- Command flags, JSON node fields, sharing commands: [reference.md](reference.md)
- Official docs: [proton.me/support/drive-cli](https://proton.me/support/drive-cli)
