# Project type variants

Read when the project type gate selects **API only** or **Library/CLI**, or when you need commit scopes for a non-full-stack project. Full-stack is the default and uses every other reference file.

## Which files each type loads

| Type | Read |
|---|---|
| Full-stack | quality, configuration, database (if data persists), deployment, authentication (if accounts) |
| API only | quality, configuration, database (if data persists), deployment, authentication (if accounts) |
| Library/CLI | quality only, plus this file |

## API only

- Layout: the full-stack layout without `frontend/` (`backend/`, `infra/`, `scripts/`, Makefile, README, AGENTS.md, `.env.example`, `.gitignore`).
- Keep config generation, database and roles (if data persists), production Docker from day one, hooks and the Makefile contract. Drop frontend steps (*Why:* tools with nothing to check only add noise): pnpm, ESLint, Prettier, Vitest, the frontend build in `make check`, `frontend` logs.
- Commit scopes: `api`, `infra`, `docs`, `general`.

## Library/CLI

- Layout: `src/<package>/` and `tests/`, with `pyproject.toml`, `uv.lock`, README, AGENTS.md, `.editorconfig` and `.gitattributes`.
- Tools: uv, Black, Ruff (lint only), mypy, pytest, pre-commit. The quality rules in [quality.md](quality.md) apply; skip the HTTP, logging-endpoint and Docker sections.
- Makefile subset: `help setup format lint typecheck test check hooks pre-commit`. Add a run target only if there is something to run. *Why:* a fixed contract of unused targets confuses agents.
- No production Docker, database, frontend, or `.env` generator unless a real requirement appears.
  *Why:* a library does not acquire a server architecture just because this skill is active.
- Commit scopes: `core`, `cli`, `docs`, `general`.

## Commit scopes at a glance

| Type | Scopes |
|---|---|
| Full-stack | `backend`, `frontend`, `infra`, `general` |
| API only | `api`, `infra`, `docs`, `general` |
| Library/CLI | `core`, `cli`, `docs`, `general` |

Format everywhere: `type(scope): subject`, subject at most 50 characters. *Why:* scopes mirror the folders, so a message says which part changed.
