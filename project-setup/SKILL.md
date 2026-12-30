---
name: project-setup
description: Use when starting or scaffolding a new project, choosing project infrastructure (stack, Docker, config, database, Makefile, hooks), auditing an existing project's setup, or when asked to apply my project defaults. Covers full-stack apps (default), API-only services and libraries/CLIs.
---

# Project setup

My standard way to start and audit a project. Every rule has a reason (**Why**) so you can judge edge cases instead of following blindly.

## 1. Determine the work

1. Inspect the repo first: manifests, lockfiles, `AGENTS.md`, Makefile, existing config. Decide whether it is an empty directory, a new project or an existing one.
2. Priority when rules conflict: **explicit user requirement > existing repo patterns > these defaults.**
   *Why:* these are defaults for new work. Forcing them onto an existing repo breaks what already works.
3. State consequential choices in a line. Ask only when requirements conflict or a decision changes product behavior; keep doing independent work meanwhile.

## 2. Project type gate

Ask once: **`[1] Full-stack (default)  [2] API only  [3] Library/CLI`**.
Skip the question when the request makes the type obvious ("a Python CLI that…") and say what you assumed.
*Why:* a wrong guess is expensive. Scaffolding Postgres, Docker and a frontend for a small CLI means deleting them afterwards.

| Type | Gets | Skips |
|---|---|---|
| Full-stack | backend, frontend, DB (if data persists), prod Docker, Makefile, hooks | nothing |
| API only | backend, DB (if data persists), prod Docker, Makefile, hooks | frontend |
| Library/CLI | `src/` layout, uv, tests, hooks, Makefile subset | Docker prod, DB, frontend, `.env` generator |

Variant details: [references/variants.md](references/variants.md).

## 3. Modes

- **Setup:** create or update the real files, then verify (section 9). Make routine choices yourself.
- **Review:** audit an existing project and report gaps. It does not edit files unless asked. Read [references/review-checklist.md](references/review-checklist.md).
- **No task given:** confirm these defaults apply and ask what to build. If project context already gives the task, continue it.

## 4. Stack

| Area | Default | Apply when |
|---|---|---|
| Python | uv, `pyproject.toml`, committed `uv.lock`, Black (format), Ruff (lint only), mypy, pytest | Python code |
| API | FastAPI, Uvicorn, Pydantic models, pydantic-settings | Python HTTP service |
| Frontend | pnpm, TypeScript, React, Vite, Tailwind, shadcn, ESLint, Prettier, Vitest | a browser UI is needed |
| Database | PostgreSQL, SQLAlchemy, Alembic | persistent relational data is needed |
| Small database | SQLite with SQLAlchemy/Alembic | only if explicitly chosen |
| Accounts | JWT bearer, `admin`/`user` roles, Argon2id | accounts are requested or required |
| Commands | root `Makefile` | recurring setup/dev/quality commands |
| Infrastructure | Docker Compose | the app needs containerized services |
| Reverse proxy | Caddy or Nginx, chosen per project; security headers always | production is served over HTTP(S) |
| CI | GitHub Actions on `main` only, Dependabot | the repo is on GitHub |

- Install from locks: `uv sync --locked`, `pnpm install --frozen-lockfile`. Run Python through `uv run`. *Why:* identical versions on every machine and in CI.
- Choose current supported Python/Node/pnpm/Postgres versions at setup time (check the official release pages, do not rely on memory) and keep existing pins. Record them in the project: `requires-python` plus `.python-version`, a Node version file (`.nvmrc`) and an exact `packageManager` entry for pnpm. Provision the pinned pnpm explicitly (host, CI and Docker); Node 25+ no longer bundles Corepack.
- A fresh scaffold has no lockfiles yet: generate them first (`uv lock`, `pnpm install`), commit them, and only then use `--locked` / `--frozen-lockfile`.
- Keep optional packages out until a requirement justifies them. Use a different backend only if the user asks or the repo already has one.
- Toolchain details (typing, hooks, logging): [references/quality.md](references/quality.md).

## 5. Project shape

```
myproject/
├── .github/        # workflows/ci.yaml, dependabot.yml (GitHub repos)
├── backend/        # app code, its tests, its Alembic migrations
│   ├── pyproject.toml   # package name: <app>-backend
│   ├── uv.lock
│   ├── .python-version
│   └── .venv/           # created by uv, git-ignored
├── frontend/       # React + Vite app; package.json, pnpm-lock.yaml, .nvmrc
├── infra/          # compose.dev.yaml, compose.prod.yaml, Dockerfiles, reverse proxy config
├── scripts/        # configure_env.py and other tooling
├── Makefile        # single entry point for every command
├── README.md       # for humans: setup and run
├── AGENTS.md       # for AI agents: this project's conventions
├── .env.example    # committed template
├── .editorconfig   # indentation, line endings, final newline
├── .gitattributes  # line-ending and binary-file rules
└── .gitignore
```

- `pyproject.toml`, `uv.lock` and `.venv` live together in the Python component's folder (`backend/`), not the repo root. From the root, use `uv run --directory backend …`.
- Name the package `<app>-backend` (for example `infra-hub-backend`). uv uses the package name as the prompt of the environment it creates, so an activated shell shows `(infra-hub-backend)`. Keep the folder itself named `.venv`. *Owner's choice. Why:* you can see which project's environment is active, while uv and editors still find `.venv` by themselves.

Libraries use `src/<package>/` and `tests/` instead, with `pyproject.toml` at the root. In existing repos keep the existing layout.
*Why:* tests and migrations travel with the backend; the Makefile is where anyone looks first; README and AGENTS.md have different readers.

*Owner's choice:* only `AGENTS.md`, no `CLAUDE.md`. Recent Claude Code versions (2.1.277+) read `AGENTS.md` when a project has no `CLAUDE.md`; older versions do not, so open the file explicitly if it was not loaded.

## 6. What to read next

| When you are… | Read |
|---|---|
| Choosing tools, typing, logging, hooks | [references/quality.md](references/quality.md) (hook starting point: [assets/pre-commit-config.example.yaml](assets/pre-commit-config.example.yaml)) |
| Creating `.env`, `configure_env.py`, `Settings` | [references/configuration.md](references/configuration.md) |
| Adding a database or migrations | [references/database.md](references/database.md) |
| Writing Compose files, Dockerfiles or the reverse proxy | [references/deployment.md](references/deployment.md) (if Caddy is chosen: [assets/Caddyfile.example](assets/Caddyfile.example)) |
| Adding GitHub Actions or Dependabot | [references/quality.md](references/quality.md) (starting points: [assets/github-ci.example.yaml](assets/github-ci.example.yaml), [assets/dependabot.example.yaml](assets/dependabot.example.yaml)) |
| Adding login/users | [references/authentication.md](references/authentication.md) |
| Building an API-only or library/CLI project | [references/variants.md](references/variants.md) |
| Reviewing an existing project | [references/review-checklist.md](references/review-checklist.md) |

Development runs apps on the host with reload and keeps infrastructure (Postgres) in Compose. Production config (containers for every service) is written from day one, but writing it never means deploying: **never deploy** unless asked.

## 7. Makefile contract

Implement only the targets that apply, with an explicit order. *Why:* one predictable command set across all projects, for you and for agents.

| Target | Contract |
|---|---|
| `help` | list commands and relevant endpoints |
| `configure` | reconcile private local config (`.env`) |
| `setup` | configure (if the project has `.env`), then install locked base and dev dependencies |
| `setup-extra EXTRA=<name>` | add one optional dependency set to the current environment |
| `setup-all` | install every optional dependency set |
| `up` / `down` | start/stop dev infrastructure, keeping data |
| `bootstrap` | wait for infra, provision DB roles, migrate, create first admin if needed |
| `migrate` | apply pending migrations |
| `dev` | run host services in the foreground; Ctrl-C stops all |
| `start` / `stop` / `restart` | run host services in the background |
| `status` / `health` | check tracked processes and readiness |
| `logs` (+ per-service) | follow files in `logs/` |
| `prod-build` / `prod-up` / `prod-down` / `prod-logs` | containerized production stack |
| `format` / `lint` / `typecheck` / `test` / `check` | quality checks |
| `audit` | check locked dependencies for known vulnerabilities |
| `hooks` / `pre-commit` | install hooks / run all hooks on all files |

- First-run order: `make setup` → `make up` → `make bootstrap` → `make dev`. Targets stop at the first failure.
- `check` = format check, lint, typecheck, deterministic tests, and the frontend build. It never modifies files (use the tools' check modes). Tests needing infrastructure or paid services stay separate.
- Optional dependencies (heavy or rarely used features) go in `[project.optional-dependencies]`; dev tools go in `[dependency-groups]`. `setup` never installs extras. `setup-extra` runs `uv sync --locked --inexact --extra <name>` and fails with the list of valid names when `EXTRA` is missing; `setup-all` runs `uv sync --locked --all-extras`. `help` lists each extra and what it enables. Create both targets only when the project has extras.
  *Why:* the default install stays small, and nobody has to guess what is optional. Plain `uv sync` removes extras, so `make setup` returns to the base install; `--inexact` lets `setup-extra` add to what is already there.
- `audit` runs `uv audit --locked` in `backend/` and `pnpm audit` in `frontend/` (`uv audit` was still experimental in late 2026: check its current flags). Keep it out of `check`. *Why:* it needs the network and its result changes when a new vulnerability is published, even if the code did not change.
- Background services: track PIDs in ignored `.run/`, write each service's output to ignored `logs/<service>.log`, stop gracefully before forcing, and target only this project's processes (PID plus identity check). *Why:* an agent cannot hold a foreground `make dev` open, but it can start in the background and read the logs.
- Reset commands are separate from `stop` and labelled as data loss.

## 8. Repository conventions

- `.gitignore` ignores `.env` and secret variants, virtualenvs, `node_modules`, `logs/`, `.run/`, generated data. Keep `.env.example`, lockfiles and templates tracked.
- Create `.editorconfig` (UTF-8, LF, final newline, trimmed trailing whitespace; 4-space indent for Python, 2-space for TypeScript, JSON, YAML and Markdown) and `.gitattributes` (`* text=auto eol=lf`, plus `binary` markers for images and model files). *Owner's choice. Why:* consistent whitespace and line endings across machines and editors mean no noisy diffs and no hook fights. LICENSE, CHANGELOG and SECURITY.md are created only when asked.
- README documents first setup, configuration, migration, development, quality checks and containerized production use. AGENTS.md records project-specific conventions.
- Commit format: `type(scope): subject`, subject at most 50 characters, optional bullet details after a blank line.
  Types: `chore docs feat fix refactor style test`. Full-stack scopes: `backend frontend infra general` (other types: see variants). *Why:* greppable history; scopes mirror folders.
- Commit only when asked.

## 9. Completion

Do not call setup done until you have run and read the output of what you built (`make check` runs the deterministic part):
locked installs; format and type checks; hooks installed and `pre-commit run --all-files`; relevant tests; production config validated with synthetic settings; a fresh migration; repeat-safe setup; `configure_env.py` tested with fake credentials.
Report checks you could not run, with the reason, instead of claiming success. *Why:* agents tend to say "done" without evidence.

Finish with: the selected stack, relevant commands, files changed, validation results, and any unresolved product decisions.
