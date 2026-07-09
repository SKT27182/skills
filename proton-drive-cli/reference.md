# Proton Drive CLI — reference

## JSON list output

`filesystem list /my-files --json` streams a JSON array. Each element is a `NodeEntity`-like object:

```json
{
  "uid": "...",
  "type": "file",
  "name": { "ok": true, "value": "report.pdf" },
  "activeRevision": {
    "ok": true,
    "value": {
      "claimedSize": 12345,
      "claimedDigests": { "sha1": "...", "sha1Verified": true },
      "modificationTime": "..."
    }
  },
  "creationTime": "...",
  "mediaType": "..."
}
```

Folders have `"type": "folder"` and may lack `activeRevision`. Use `name.ok` / `name.value`; fall back to `uid` if name missing.

For sync diffing, compare files by **remote path** + **sha1** (preferred) or **size** / **modificationTime**.

## filesystem download

```
proton-drive filesystem download <remote-path>... <localFolder> [options]
```

- Multiple remote paths allowed; last arg is local destination directory
- Preserves folder structure under `localFolder`
- Options: `--conflict-strategy`, `--file-conflict-strategy`, `--folder-conflict-strategy` (`skip`, `merge`, `replace`, `keep-both`; download files omit `merge`)

## filesystem upload

```
proton-drive filesystem upload <localPath>... <parentPath> [options]
```

- Last arg is remote **parent** folder (e.g. `/my-files/Reports`)
- `--skip-thumbnails` / `-t` — skip WebP thumbnail generation
- `replace` on conflict calls `trashNodes` internally before upload

## filesystem trash / delete

- `trash` — moves nodes to trash from `/my-files`, `/devices`, `/photos`
- `delete` — **permanent** delete; only paths under `/trash` or `/photos-trash`

## Sharing (automation)

```bash
proton-drive sharing status /my-files/Reports --json
proton-drive sharing invite --user user@pm.me --role editor /my-files/Reports
proton-drive sharing remove --user user@pm.me /my-files/Reports
```

Roles: viewer, editor, admin.

## Auth

```bash
proton-drive auth login    # browser; starts event subscriptions internally
proton-drive auth logout
```

Re-auth for one account:

```bash
PROTON_DRIVE_CACHE_DIR=/path/to/account-cache proton-drive auth login
```

## Short command aliases

Unique prefixes work (`proton-drive fs list`, etc.) per official docs.

## SDK guidance relevant to CLI users

From [SDK README](https://github.com/ProtonDriveApps/sdk):

- Prefer **event-based sync** over aggressive polling when building clients (CLI login subscribes to events internally, but exposes no watch command)
- Do not poll/recurse the tree more often than necessary
- SDK is evolving; breaking crypto model update planned

## Official download URLs (pattern)

```
https://proton.me/download/drive/cli/<version>/linux-x64/proton-drive
https://proton.me/download/drive/cli/<version>/linux-arm64/proton-drive
```

Checksums listed on [index page](https://proton.me/download/drive/cli/index.html).

## ProtonDrive sync repo config schema

`config/accounts.yaml`:

```yaml
accounts:
  - id: user@email.com
    remote_root: /my-files
    local_dir: accounts/user@email.com/sync
    cache_dir: accounts/user@email.com/.proton-data
    mode: cloud-to-local    # or bidirectional
    poll_interval_sec: 5
```

## Troubleshooting

| Symptom | Likely cause |
|---------|----------------|
| `libsecret` / `Could not connect` | Keyring not running or libsecret missing |
| `Failed to load session` | Not logged in for this `PROTON_DRIVE_CACHE_DIR` |
| Conflict error with `--json` | Pass explicit `--conflict-strategy` |
| Slow `once` with no changes | Full recursive list of `/my-files`; expected |
| Docs missing locally | CLI skips Proton Docs/Sheets on download |
