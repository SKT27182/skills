# Review mode checklist

Read when auditing an existing project against these standards.

## Rules

- Review mode inspects and reports. It **does not edit** files unless the user asks for fixes.
  *Why:* an audit should be safe to run on any repo, and the owner decides which gaps are worth fixing.
- Identify the project type first (full-stack, API only, Library/CLI) and audit only the areas that apply. *Why:* reporting a missing database in a CLI is noise that hides real findings.
- Existing repo patterns are not gaps. A project that uses another formatter, migration tool or layout consistently is fine; flag it only if it is inconsistent or unsafe.
  *Why:* the defaults are for new work, not a mandate to rewrite what works.
- Infer the project type from repo evidence (folders, manifests, Compose files). Run read-only checks where you can: list and read files first. Tool `--check` modes are not automatically read-only (some write caches or sync environments), so prefer inspection and say exactly what you ran and what you could not run. *Why:* an audit that hides its blind spots gives false comfort.

## Checklist

| Area | Look for | Detail in |
|---|---|---|
| Toolchain and locks | uv/pnpm lockfiles committed and used with `--locked` / `--frozen-lockfile`; Black, Ruff, mypy, pytest present; full type annotations; Ruff hook before Black; `make audit` exists | quality.md |
| Layout and docs | expected folders; `pyproject.toml`, `uv.lock` and `.venv` together; package named so the venv prompt identifies the project; `AGENTS.md` and README cover setup, config, migrations, dev, checks, prod | [SKILL.md](../SKILL.md) |
| Config and secrets | one private `.env`, committed `.env.example`; no secrets in git; generator never rotates; Vite exposes only `VITE_*` | configuration.md |
| Database | Alembic migrations; migration vs application role; app role cannot write `alembic_version`; RLS on user- or tenant-owned tables, user set per transaction, tested as the app role; no migration on app start; no destructive reset in startup | database.md |
| Dev/prod parity | prod Compose and Dockerfiles exist; non-root, pinned images, healthchecks, no source mounts; configs agree on names, ports, env, order | deployment.md |
| Docker names and limits | top-level `name:` in every Compose file (high severity if missing: volumes can be shared between apps); `<app>_<role>` images with a version or SHA tag; log rotation and resource limits | deployment.md |
| Makefile | applicable targets present; extras have their own install targets; `check` complete; background services use `.run/` and `logs/` | [SKILL.md](../SKILL.md) |
| Logging and health | JSON logs, no secrets, liveness and readiness endpoints | quality.md |
| Reverse proxy | one public entry point; HTTPS with persisted certificates; security headers; forwarded headers trusted only from the proxy | deployment.md |
| Pre-commit | config committed and pinned; Prettier check for frontends; secret, private-key and large-file checks; hooks installed; mypy as local hook | quality.md |
| Accounts (if any) | Argon2id, server-fixed JWT algorithms, ownership checks, last-admin protection, login throttling | authentication.md |
| Repo hygiene | `.gitignore` covers `.env`, `logs/`, `.run/`; commit messages follow the format | [SKILL.md](../SKILL.md) |
| CI and evidence | on GitHub: workflow triggers only on pushes to `main`, read-only permissions, SHA-pinned actions, runs `make check`; Dependabot configured; otherwise documented commands run the checks | quality.md |

## Report format

For each finding give:

- **Area** and the **gap** (what is missing or wrong, with the file path).
- **Severity:** high (security or data loss), medium (breaks reproducibility or maintainability), low (polish). *Why:* so the owner fixes the dangerous gaps first.
- **Effect:** what goes wrong if it stays.
- **Suggested change:** the smallest fix.

End with a **Not checked** list: each area or command you skipped and the concrete reason.
