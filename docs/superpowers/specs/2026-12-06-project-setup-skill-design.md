# `project-setup` skill: design

Status: awaiting approval. Every rule below was chosen by the owner in a question-by-question review.

## Intent

When the owner starts a new project, the agent should set it up the same way every time: same stack, same commands, same safety rules. The skill also has a Review mode that audits an existing project against the same standards. The owner wants to understand every rule and why it exists, so each rule in the skill carries a one-line reason.

## Goals

- One skill, `project-setup`, in this repo as `project-setup/`.
- Full-stack (Python + React + Postgres) is the default path. API-only and library/CLI are lighter variants that load less.
- Rules are specific enough that two runs produce the same project.
- Completion requires evidence (commands actually run), not claims.

## Non-goals

- No deployment. Writing production config never means deploying.
- No SSO, cookie sessions, shared workspaces or super-admin by default; add only when asked.
- No bundled `configure_env.py`. It is described in prose and written per project (owner's decision).

## Anti-goals (a failure even if it "works")

- Scaffolding Postgres/Docker/frontend for what was meant to be a small CLI.
- Overwriting or rotating existing secrets on a re-run.
- Forcing these defaults onto an existing repo that already has its own patterns.
- Saying "done" without running the checks.

## Approaches considered

| Option | Verdict |
|---|---|
| A. One large `SKILL.md` | Loads everything every time; harder to follow and maintain |
| **B. Short `SKILL.md` + `references/` files (chosen)** | Loads detail only when relevant; variants load only what they need |
| C. Separate setup and review skills | Duplicates shared standards, which drift apart |

## Structure

```
project-setup/
├── SKILL.md                    # gate, modes, stack table, layout, Makefile contract,
│                               # repo conventions, completion checklist
└── references/
    ├── quality.md              # Python/frontend toolchains, typing, pre-commit, logging
    ├── configuration.md        # .env / .env.example / configure_env.py rules, Settings, Vite
    ├── database.md             # SQLAlchemy, Alembic, two-role split, bootstrap, verification
    ├── deployment.md           # host dev vs containerized prod, Compose, Dockerfiles
    ├── authentication.md       # optional JWT user management
    ├── variants.md             # API-only and library/CLI differences, commit scopes
    └── review-checklist.md     # Review mode audit list and report format
```

`SKILL.md` stays near 150 lines and tells the agent which reference to read and when.

## Decisions (the owner's, as made)

**Project type gate.** At the start, ask one question: `[1] Full-stack (default) [2] API only [3] Library/CLI`. Skip it when the request makes the type obvious and state what was assumed. Explicit user requirements beat these defaults; existing repo patterns are preserved.

**Modes.** Setup, Review (audit and report; edit only if asked), and invocation with no task (confirm the defaults apply, ask what to build, or continue if context already gives the task).

**Python.** uv + `pyproject.toml` + committed `uv.lock`; install with `uv sync --locked`; run via `uv run`. Black formats. Ruff lints only. mypy type-checks. pytest tests. Full type annotations on all functions (`-> None` included).

**Frontend.** pnpm (frozen lockfile), TypeScript, React, Vite, Tailwind, shadcn. ESLint + Prettier + Vitest. UI controls only where they do something useful.

**Layout (full-stack).** `backend/ frontend/ infra/ scripts/ Makefile README.md AGENTS.md .env.example .gitignore`. Light variants: `src/<package>/` + `tests/`. `AGENTS.md` only; no `CLAUDE.md`.

**Configuration.** One private root `.env`, one committed `.env.example`. `scripts/configure_env.py` (stdlib only, written per project from the rules in `references/configuration.md`): never rotate existing values, 0600 atomic writes, print variable names not values, derive dependent URLs, detect mismatches. App reads config through a pydantic-settings `Settings` class. Vite reads the root env; only `VITE_*` reaches the browser.

**Database.** Postgres + SQLAlchemy + Alembic (SQLite only if explicitly chosen). Explicit migration step, readiness wait, serialized migrations, no destructive reset on startup. Two roles: migration (schema) and app (data only), with default privileges for future objects. Verify fresh init and upgrade-with-data.

**Auth (optional).** JWT bearer, `admin`/`user`, Argon2id, seed-once admin, owner-scoped records, backend status re-check, login throttling. SSO, cookies, shared workspaces, super-admin are not default.

**Dev/prod.** Dev: apps on host with reload, infrastructure in Compose (`infra/compose.dev.yaml`). Prod config written from day one (`infra/compose.prod.yaml` + Dockerfiles, non-root, pinned images, health checks). Dev and prod must agree on service names, ports, env inputs, startup order. Never deploy unless asked.

**Makefile.** Full contract kept: `help configure setup up down bootstrap migrate dev start stop restart status health logs prod-build prod-up prod-down prod-logs format lint typecheck test check hooks pre-commit`. Only applicable targets per project. Background processes: tracked PIDs in `.run/`, logs in `logs/`, identity-checked shutdown. Reset commands are separate and labelled.

**Logging.** JSON lines. Stdlib `logging` + `python-json-logger` by default; `structlog` as an optional upgrade for multi-step flows needing automatic context. UTC timestamp, level, logger, message, request/job IDs, structured exceptions, no secrets. Liveness and readiness endpoints.

**Pre-commit.** Black, Ruff, whitespace/EOF, YAML validation, `detect-secrets`, `detect-private-key`, `check-added-large-files`. Pinned revisions. mypy and pnpm checks as local hooks (`pass_filenames: false`) using locked deps. `make hooks`, `make pre-commit`. Full tests in `make check` and CI.

**Commits.** `type(scope): subject`, subject ≤ 50 chars. Types: chore, docs, feat, fix, refactor, style, test. Full-stack scopes: backend, frontend, infra, general. Light variants use adapted scopes (`core`, `cli`, `docs`, `general`; API-only: `api`, `infra`, `docs`, `general`). Commit only when asked.

**Completion.** Verify what was built: locked installs, format/type checks, hooks installed and all-files run, tests, prod config validated with synthetic settings, fresh migration, repeat-safe setup, `configure_env.py` tested with fake credentials. Report anything not run and why. Final report: stack, commands, files changed, validation results.

## Added after audit

- `assets/pre-commit-config.example.yaml`: one tested starting config (owner's choice; no other scripts or templates are bundled, because a generic validator or full Makefile/Compose template would go stale).
- `.editorconfig` and `.gitattributes` in every project; LICENSE, CHANGELOG and SECURITY.md only on request.
- Not added by owner decision: CI workflow, Dependabot/image scanning, README skeleton.
- Correctness fixes from a GPT audit, verified against official docs (default-privileges `FOR ROLE`, Postgres 18 volume path, JWT claims, pydantic-settings `extra="ignore"`, detect-secrets baseline, version pinning).

## Notable choices (each marked in the files with its reason)

- Ruff for linting only, configured so it never conflicts with Black (no `ruff format`, matching line length).
- Strict mypy for new code.
- `detect-secrets` as the named secret scanner and `check-added-large-files`.
- A note that Claude Code does not read `AGENTS.md` automatically.
- Commit scopes for the lighter variants.
- Named frontend tools: ESLint, Prettier, Vitest.

## Constraint: no mention of any source

No file in the skill, or anywhere in this repo, may mention the external source this design was inspired by: its repository, author, skill name or link, or phrases like "as in the original/reference". The skill must read as the owner's own. Before finishing, grep the new files for the source's author handle, its skill name, `github.com`, and the words `original` and `reference skill`, and remove any hit.

## Left to the builder

- Exact pinned versions for Python, Node, pnpm, Postgres and hook revisions (choose current supported versions at setup time, and record them).
- Wording of each reference file; keep every rule paired with its one-line reason.
- Adding a one-line install example for `project-setup` to the root README. `skills-lock.json` is generated by the installer and is not edited by hand.
