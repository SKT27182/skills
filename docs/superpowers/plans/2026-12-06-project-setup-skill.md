# project-setup Skill Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Write the `project-setup` skill (one `SKILL.md` plus seven reference files) that sets up or audits a new project the owner's way.

**Architecture:** A short `SKILL.md` holds the type gate, modes, stack table, layout, Makefile contract, repo conventions and completion checklist, and says which reference file to read when. Detail lives in `references/`, loaded only when relevant. "Tests" for this deliverable are content checks (`grep`), a link check and a forbidden-string check, because the output is markdown.

**Tech Stack:** Markdown with YAML frontmatter; shell (`grep`, `wc`) for checks.

**Spec:** `docs/superpowers/specs/2026-12-06-project-setup-skill-design.md`. Read it first; it holds every decision. This plan adds the per-file content lists the spec summarizes.

## Global Constraints

- Skill folder: `project-setup/` at the repo root. Frontmatter `name: project-setup`; `description` starts with "Use when" and states triggers only, never a summary of the workflow.
- No file may mention the external source this was inspired by: its repo, author, skill name, link, or phrases like "as in the original/reference". Final grep must be clean.
- `SKILL.md` ≤ 170 lines. References are one level deep, linked relatively from `SKILL.md`, each with a "read when" line.
- Every rule is paired with a one-line reason ("Why: ..."). Owner choices beyond the baseline are tagged with an italic line `*Owner's choice: ...*`.
- Default type is full-stack; light variants are API-only and library/CLI.
- Explicit user requirements beat the defaults; existing repo patterns are preserved. Never deploy unless asked. Never create `CLAUDE.md`; only `AGENTS.md`.
- Commit only when the owner asks. Commit style `feat: add project-setup skill` plus the required trailer.

## Review Focus

- Request names the type outright ("a CLI that..."): the gate is skipped and the assumption is stated (Task 1).
- Existing repo with its own tooling: keep it, do not impose these defaults (Task 1).
- Re-running setup on a project that already has `.env`: no secret is rotated or overwritten (Task 3).
- User asks for SQLite, or the project needs no database: no Postgres, roles or Alembic roles are scaffolded unprompted (Task 4).
- Review mode: reports gaps, edits nothing unless asked (Task 8).

Helper used by every check below (define once in the shell):

```bash
has() { f=$1; shift; for k in "$@"; do grep -qiF -- "$k" "$f" || { echo "MISSING in $f: $k"; return 1; }; done; echo "ok $f"; }
```

---

### Task 1: SKILL.md

**Files:**
- Create: `project-setup/SKILL.md`

**Interfaces:**
- Produces: links to `references/{quality,configuration,database,deployment,authentication,variants,review-checklist}.md`; those files must exist by Task 9.

- [ ] **Step 1: Write the failing check**

```bash
has project-setup/SKILL.md "name: project-setup" "Full-stack" "API only" "Library/CLI" "Review" "references/quality.md" "references/review-checklist.md" "AGENTS.md" "never deploy" "make check"
```
Expected: FAIL (file missing).

- [ ] **Step 2: Write `project-setup/SKILL.md`** with these sections, in this order, each rule with a Why line:
  1. Frontmatter (`name`, `description`: Use when starting/scaffolding a project, choosing project infrastructure, auditing an existing setup, or asked to use the owner's project defaults).
  2. **Determine the work.** Inspect the repo first (manifests, AGENTS.md, commands). Priority: explicit user requirement > existing repo patterns > these defaults.
  3. **Type gate.** Ask once: `[1] Full-stack (default) [2] API only [3] Library/CLI`. Skip when the request makes it obvious and state the assumption. Table of what each type gets and skips (library/CLI: no Docker prod, DB or frontend).
  4. **Modes.** Setup (create files, verify, decide routine details without asking); Review (inspect and report; edit only when asked; read `review-checklist.md`); no task (confirm defaults apply, ask what to build, or continue if context gives the task).
  5. **Stack table** (area, default, apply-when): Python (uv, pyproject, `uv.lock` committed, Black, Ruff lint-only, mypy, pytest); API (FastAPI, Uvicorn, Pydantic, pydantic-settings); Frontend (pnpm, TypeScript, React, Vite, Tailwind, shadcn, ESLint, Prettier, Vitest); Database (Postgres, SQLAlchemy, Alembic; SQLite only if explicitly chosen); User management (optional JWT, admin/user); Local commands (root Makefile); Infrastructure (Docker Compose). Add: use locked installs (`uv sync --locked`, `pnpm install --frozen-lockfile`), `uv run` for Python commands; pin runtime versions chosen at setup time.
  6. **Project shape.** Full-stack layout tree (`backend/ frontend/ infra/ scripts/ Makefile README.md AGENTS.md .env.example .gitignore`); `src/<package>/` for libraries. Owner's choice: `AGENTS.md` only, plus one line that Claude Code does not read it automatically.
  7. **Reading map.** One line per reference file: read when.
  8. **Makefile contract.** The full target table (help configure setup up down bootstrap migrate dev start stop restart status health logs prod-build prod-up prod-down prod-logs format lint typecheck test check hooks pre-commit), only applicable targets per project; `check` = format check, lint, typecheck, deterministic tests, frontend build; infra/paid tests separate; background services: PIDs in ignored `.run/`, logs in ignored `logs/<service>.log`, identity-checked graceful stop; reset commands separate and labelled as data loss.
  9. **Repository conventions.** What `.gitignore` ignores and keeps; README must document first setup, config, migration, dev, checks, production; AGENTS.md holds project conventions. Commit format `type(scope): subject` (≤ 50 chars; types chore/docs/feat/fix/refactor/style/test; scopes backend/frontend/infra/general; variant scopes in `variants.md`); commit only when asked.
  10. **Completion.** Verify what was built: locked installs, format/type checks, hooks installed and `pre-commit run --all-files`, tests, prod config validated with synthetic settings, fresh migration, repeat-safe setup, `configure_env.py` tested with fake credentials. Report anything not run and why. Final report: stack, commands, files changed, validation results. Writing production config never means deploying.

- [ ] **Step 3: Run the check from Step 1**
Expected: `ok project-setup/SKILL.md`. Also `wc -l project-setup/SKILL.md` ≤ 170.

- [ ] **Step 4: Review-focus checks**

```bash
has project-setup/SKILL.md "obvious" "existing repo" "explicit user requirement"
```
Expected: ok.

---

### Task 2: references/quality.md

**Files:**
- Create: `project-setup/references/quality.md`

- [ ] **Step 1: Failing check**

```bash
has project-setup/references/quality.md "python-json-logger" "structlog" "detect-secrets" "detect-private-key" "check-added-large-files" "pass_filenames: false" "ESLint" "Prettier" "Vitest" "liveness" "readiness"
```
Expected: FAIL.

- [ ] **Step 2: Write the file** (each rule with a Why line), sections:
  - **Python toolchain:** Black formats; Ruff lints only (no `ruff format`, line length equal to Black's, Why: avoid two formatters fighting; *Owner's choice*); mypy strict for new modules, narrow justified `Any`/ignores; full annotations incl. `-> None`; typed models/dataclasses/TypedDict; pytest. Respect an existing repo's type checker.
  - **Frontend toolchain:** TypeScript types for props and public contracts; ESLint + Prettier + Vitest (*Owner's choice*); build validation in `check`.
  - **Logging:** JSON lines; stdlib `logging` + `python-json-logger` by default; `structlog` optional for multi-step flows needing automatic request/job context (*Owner's choice*); fields: UTC timestamp, level, logger/service, message/event, request/job IDs, exceptions as structured fields; level configurable; no secrets or sensitive bodies; third-party tool output captured as emitted; containers log JSON to stdout/stderr; liveness and dependency-aware readiness endpoints.
  - **Pre-commit:** `.pre-commit-config.yaml` committed; hooks: Black, Ruff, trailing-whitespace, end-of-file, YAML check, `detect-secrets`, `detect-private-key`, `check-added-large-files` (*Owner's choice*); remote revisions pinned; mypy and pnpm checks as `local` hooks via `uv run`/`pnpm`, `pass_filenames: false`, scoped to relevant files, using locked deps and never installing during a commit; `make hooks` (`uv run --locked pre-commit install`), `make pre-commit` (`run --all-files`); pre-commit in dev dependencies; full tests stay in `make check` and CI.

- [ ] **Step 3: Run the check.** Expected: ok.

---

### Task 3: references/configuration.md

**Files:**
- Create: `project-setup/references/configuration.md`

- [ ] **Step 1: Failing check**

```bash
has project-setup/references/configuration.md "0600" "never rotate" "atomic" "pydantic-settings" "SecretStr" "VITE_" "mismatch" "synthetic"
```
Expected: FAIL.

- [ ] **Step 2: Write the file**, sections:
  - **Overview:** one private root `.env`, one committed `.env.example` (required values and safe non-secret defaults). `scripts/configure_env.py` is written per project from these rules, standard library only so it runs before dependencies install (*Owner's choice: described here, not bundled*).
  - **Inputs and precedence:** root resolved from script location; reads `.env.example` and `.env`; keeps existing values and custom keys; fills missing from generated candidates or template defaults; empty generated-secret field counts as missing; resolve non-secret settings before derived ones; DB URLs built from resolved host/port/name with URL-encoded parts; separate host and in-container addresses; keep explicit custom URLs and report a mismatch instead of silently replacing; process-env overrides documented, never adopted into files implicitly.
  - **Private, repeatable writes:** `secrets` module for JWT key, bootstrap password, DB credentials; **never rotate** existing keys on routine setup; well-defined dotenv format (quotes, `#`, `=`, `$`, empty values round-trip; reject multiline); Python and Vite load via parsers; Compose gets its env file explicitly; prefer a launcher that passes parsed vars over `include`/shell sourcing; temp file in the destination dir with mode `0600`, flush, **atomic** replace; serialize concurrent writes; print variable names and file path, never values; secrets excluded from git, image contexts, examples, errors, logs.
  - **Consumers:** typed `Settings` (pydantic-settings, absolute root `.env`), `SecretStr`, hidden input in validation errors, fail fast on missing/invalid; Vite env dir points at root, only `VITE_*` is public, dev `/api` proxy, frontend env is build-time public; each production container receives only its own settings (API gets the app DB URL, not migration or bootstrap credentials).
  - **Verification:** temporary synthetic files; first creation, stable reruns, retained custom keys, newly added template keys, blank-secret replacement, special-character round trips, derived URLs, mismatch detection, 0600 permissions, malformed input, interrupted write; never real secrets.

- [ ] **Step 3: Review-focus check** (re-run keeps existing secrets)

```bash
has project-setup/references/configuration.md "existing" "routine setup"
```
Expected: ok for both checks.

---

### Task 4: references/database.md

**Files:**
- Create: `project-setup/references/database.md`

- [ ] **Step 1: Failing check**

```bash
has project-setup/references/database.md "Alembic" "migration role" "application role" "future" "fresh" "upgrade" "SQLite" "no database"
```
Expected: FAIL.

- [ ] **Step 2: Write the file**, sections:
  - **When it applies:** only for persistent relational data; no database means none of this is scaffolded; SQLite (with SQLAlchemy/Alembic) only when explicitly chosen; keep an existing alternative migration system if the repo has one.
  - **Migrations:** Alembic versioned migrations in `backend/`; review autogenerated ones (Why: can misread renames as drop+add); run as an explicit step (`make migrate`/`bootstrap`), never silently on app startup; new migration per later change.
  - **Roles:** migration role (schema changes) and app role (runtime data only); default privileges cover future objects; privileged credentials never in the runtime API container; documented provisioning using bootstrap credentials only for provisioning; no extra roles/schemas/extensions unless the project requires them (*Owner's choice: split kept as default*).
  - **Bootstrap order:** wait for readiness, provision roles, migrate, create initial admin if accounts exist; serialize concurrent bootstrap/migrations; fail clearly; no destructive reset in routine startup (separate labelled command).
  - **Verification:** fresh initialization works; an upgrade preserves existing rows; repeated bootstrap is safe.

- [ ] **Step 3: Run the check.** Expected: ok.

---

### Task 5: references/deployment.md

**Files:**
- Create: `project-setup/references/deployment.md`

- [ ] **Step 1: Failing check**

```bash
has project-setup/references/deployment.md "compose.dev.yaml" "compose.prod.yaml" "non-root" "healthcheck" ".dockerignore" "day one" "do not deploy" "service names"
```
Expected: FAIL.

- [ ] **Step 2: Write the file**, sections:
  - **Development:** apps on host with reload; infrastructure in `infra/compose.dev.yaml`; loopback-bound, configurable ports, named volumes, healthchecks, port-availability check; host apps use published ports; containers use service names and internal ports (never `127.0.0.1` inside a container); app setup, infra start and schema bootstrap are separate steps a full-stack start command can order; foreground dev stops all children on interrupt; background commands track project PIDs only.
  - **Production, from day one** (*Owner's choice*): `infra/compose.prod.yaml` plus a Dockerfile per deployable service; backend image from locked deps, runtime deps only, non-root; frontend built with frozen lockfile and served by a production web server with SPA and `/api` routing; no source mounts, reload, dev servers or Vite preview; `.dockerignore` excludes `.env`, secrets, venvs, node_modules, data, logs; pinned image versions; healthchecks, restart policies, persistent volumes, one documented public entry point, private databases; provision roles, migrate once under concurrency control, bootstrap admin before admitting traffic (one-shot job or ordered commands); secrets injected at runtime, operator-supplied; JSON logs to stdout/stderr; document data locations, backup, restore.
  - **Agreement:** dev and prod must agree on service names, networking, ports, env inputs, startup order.
  - **Validation:** validate Compose interpolation with synthetic settings, inspect Dockerfiles, build/smoke-test when the environment allows; do not print resolved real secrets via `docker compose config`; provide and document commands but do not deploy unless asked.

- [ ] **Step 3: Run the check.** Expected: ok.

---

### Task 6: references/authentication.md

**Files:**
- Create: `project-setup/references/authentication.md`

- [ ] **Step 1: Failing check**

```bash
has project-setup/references/authentication.md "Argon2id" "Bearer" "admin" "last active administrator" "ownership" "throttl" "SSO"
```
Expected: FAIL.

- [ ] **Step 2: Write the file**, sections:
  - **Scope:** optional; only when accounts are needed. SSO, cookie sessions, shared workspaces and a super-admin tier are not default; ask before adding (*Owner's choice*).
  - **Accounts and bootstrap:** `admin` and `user`; Argon2id via a maintained library, offloaded from async request handling; safe user representations; initial admin password generated into private config; seed-once, serialized; restarts never reset passwords, reactivate users or grant roles; last active administrator preserved; self-lockout guarded; login and current-user endpoints plus needed account operations.
  - **JWT:** maintained library; fixed server-side algorithms; validate signature, issuer, subject, expiry; bounded configurable lifetimes; `Authorization: Bearer`; tokens out of URLs, logs, errors; browser storage is a documented choice; recheck account status and permissions per request; honest logout/reset semantics, with a token version or revocation list if immediate invalidation is required; login throttling and generic failure messages; protect downloads and streams too.
  - **Ownership:** records scoped to their owner in backend queries/services; Why: authentication alone does not stop one user reading another's data; admin access follows actual product needs.
  - **Verification:** anonymous rejected, bad login, expired and malformed JWT, disabled user, admin-only operations, cross-user denial, bootstrap rerun safe, last-admin protection.

- [ ] **Step 3: Run the check.** Expected: ok.

---

### Task 7: references/variants.md

**Files:**
- Create: `project-setup/references/variants.md`

- [ ] **Step 1: Failing check**

```bash
has project-setup/references/variants.md "API only" "Library/CLI" "src/" "core" "cli" "api" "scopes"
```
Expected: FAIL.

- [ ] **Step 2: Write the file**:
  - **API only:** backend layout without `frontend/`; keep config, DB (if needed), prod Docker, hooks, Makefile subset (no frontend steps); commit scopes `api`, `infra`, `docs`, `general`.
  - **Library/CLI:** `src/<package>/` plus `tests/`; uv, Black, Ruff, mypy, pytest, pre-commit, README, AGENTS.md; Makefile subset (`help setup format lint typecheck test check hooks pre-commit`); no Docker prod server, DB, frontend, or `.env` generator unless a requirement appears (Why: a library does not acquire a server architecture); scopes `core`, `cli`, `docs`, `general`.
  - **Full-stack scopes** repeated for reference: `backend`, `frontend`, `infra`, `general`.
  - **Mapping table:** which reference files each type loads.

- [ ] **Step 3: Run the check.** Expected: ok.

---

### Task 8: references/review-checklist.md

**Files:**
- Create: `project-setup/references/review-checklist.md`

- [ ] **Step 1: Failing check**

```bash
has project-setup/references/review-checklist.md "does not edit" "gap" "effect" "suggested" "Not checked" "severity"
```
Expected: FAIL.

- [ ] **Step 2: Write the file**:
  - **Rule:** Review mode inspects and reports; it does not edit files unless the owner asks for fixes (Review-focus line, verbatim intent: "does not edit").
  - **Method:** identify the project type first; audit only applicable areas; existing repo patterns are not gaps.
  - **Checklist** grouped by area with one line each (toolchain and locks, layout and AGENTS.md, config and secrets, DB and roles, dev/prod parity, Makefile targets, logging and health, pre-commit, gitignore, README, commits, completion evidence), each pointing to its reference file.
  - **Report format:** per finding: area, gap, severity (high/medium/low), effect, suggested change; then a "Not checked" list with reasons.

- [ ] **Step 3: Run the check.** Expected: ok.

---

### Task 9: README entry and final verification

**Files:**
- Modify: `README.md` (add `npx skills add SKT27182/skills --skill project-setup -a claude-code -g -y` under "Install one skill", and `project-setup` to the skill list in the interactive step)

- [ ] **Step 1: Link and frontmatter check**

```bash
cd project-setup
for r in $(grep -o 'references/[a-z-]*\.md' SKILL.md | sort -u); do test -f "$r" && echo "ok $r" || echo "BROKEN $r"; done
ls references | wc -l   # expect 7
head -4 SKILL.md        # name: project-setup, description starts "Use when"
wc -l SKILL.md          # ≤ 170
```
Expected: no BROKEN; 7 files; all seven referenced from SKILL.md.

- [ ] **Step 2: Forbidden-string check**

```bash
cd .. && grep -rniE "hari|project-defaults|as in the (original|reference)|reference skill" project-setup README.md; echo "exit $?"
```
Expected: no output and `exit 1`. The check covers only the shipped skill and README, because this plan's own command line contains the search terms.

- [ ] **Step 3: Why-line check.** Every reference file has at least five "Why" lines:

```bash
for f in project-setup/references/*.md; do echo "$f $(grep -ci 'why' $f)"; done
```
Expected: each ≥ 5.

- [ ] **Step 4: Stage, and commit when the owner asks**

```bash
git add project-setup README.md docs/superpowers
git commit -m "feat: add project-setup skill" -m "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```
