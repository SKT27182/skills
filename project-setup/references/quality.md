# Quality: toolchains, typing, logging, pre-commit

Read when choosing tools, setting up checks, adding logging or health endpoints, writing `.pre-commit-config.yaml`, or adding GitHub Actions and Dependabot.

## Python toolchain

- **uv + `pyproject.toml` + committed `uv.lock`.** Install with `uv sync --locked`; run everything with `uv run`.
  *Why:* the lockfile makes every machine and CI resolve identical versions.
- **Black formats. Ruff lints only. mypy type-checks. pytest tests.**
  *Owner's choice:* Ruff is configured for linting only: no `ruff format`, and its line length equals Black's. Leave `E501` off unless chosen deliberately, because it can flag valid Black output.
  *Why:* two formatters would rewrite each other's output on every commit.
- **Annotate everything:** explicit parameter and return types on all functions (`-> None` included) and class attributes. Use typed models, dataclasses or `TypedDict` for structured data. Keep `Any` and `# type: ignore` narrow and justified.
  *Why:* wrong code fails loudly for you and for the AI agent working in the repo.
- **mypy strict for new modules**; scope exceptions to the dependencies that need them. *Owner's choice.* If an existing repo already uses another type checker, keep it.
- Do not add Ruff to an existing repo that already has a linter; respect what is there.

- **Vulnerability check:** `make audit` (`uv audit`, `pnpm audit`). Run it before a release and after changing dependencies. Report findings with the fixed version; do not hide them with ignore rules without a written reason.

## Frontend toolchain

- TypeScript types for component props and public contracts; let inference handle simple local values.
- **ESLint + Prettier + Vitest** (use `vitest run` in `make check`, not watch mode). *Owner's choice:* the most widely known tools, which agents handle reliably.
- Include the frontend build in `make check`. *Why:* type errors and broken imports often appear only at build time.
- Add UI controls only when they do something useful or show relevant state. *Why:* agents tend to pad interfaces with decorative buttons.

## Logging

- **Application logs are JSON, one object per line.** Standard `logging` + `python-json-logger` by default. Import `from pythonjsonlogger.json import JsonFormatter`; the older `pythonjsonlogger.jsonlogger` path is deprecated and warns.
  *Owner's choice:* `structlog` is an optional upgrade when a project has multi-step flows (agent pipelines) that need request or job context attached automatically.
- Fields: UTC timestamp, level, service/logger name, message or event, request/job IDs when they exist, exceptions as structured fields.
- Level is configurable through `.env`. Never log secrets or sensitive request bodies.
  *Why:* JSON lines can be filtered by tools and agents (`jq 'select(.level=="ERROR")' logs/backend.log`, after mapping the formatter's `levelname` field to `level`); request IDs let you follow one request across services.
- Third-party development-tool output (Vite, uvicorn) is captured as emitted; it need not be JSON.
- In containers, write JSON to stdout/stderr and let the container runtime collect it.
- **Two health checks:** *liveness* (the process is up) and dependency-aware *readiness* (the database and other dependencies are reachable).
  *Why:* a container can be alive but useless; use liveness to detect a stuck process and readiness to hold traffic or gate startup. Docker healthchecks and `make health` use them. A Docker healthcheck only marks a container unhealthy; it does not restart it (restart policies react to exits).

## Pre-commit hooks

Use `pre-commit` in every git repo and commit `.pre-commit-config.yaml`. Start from [../assets/pre-commit-config.example.yaml](../assets/pre-commit-config.example.yaml) (tested; re-check each pinned `rev` when copying). The Ruff lint hook id is `ruff-check` (the plain `ruff` id is a legacy alias).

- **Hooks:** Ruff, Black (in that order), trailing-whitespace, end-of-file-fixer, YAML check, `detect-secrets`, `detect-private-key`, `check-added-large-files`.
  *Owner's choice:* `detect-secrets` (pure Python, no extra binary) and `check-added-large-files` (set `--enforce-all` in the hook args so already-tracked files are checked too; stops datasets or model weights being committed by accident).
  *Why:* a committed secret stays in git history forever; catching it at commit time is the only cheap moment.
- **Ruff runs before Black.** *Why:* `ruff --fix` changes code; if Black ran first, the commit could contain unformatted fixes.
- Pass Black its config explicitly (`--config backend/pyproject.toml`). *Why:* when a commit also touches Python files outside `backend/`, Black looks for its config at the repo root, finds none and silently uses its defaults.
- **detect-secrets needs a baseline:** run `detect-secrets scan > .secrets.baseline`, review it, commit it, and pass `args: ['--baseline', '.secrets.baseline']` to the hook. Generate the baseline with the hook's pinned version, audit every entry, and never baseline a real secret (rotate it instead). *Why:* the baseline records already-reviewed findings so the hook only fails on new ones.
- **Pin every remote hook revision.** *Why:* an unpinned update can break everyone's commits overnight.
- **mypy and frontend checks run as `local` hooks** (`language: system`) through `uv run --directory backend --no-sync` and `pnpm --dir frontend`, so they use the project's locked dependencies and configuration. Whole-project checks use an explicit working directory, `pass_filenames: false`, and `files:` patterns so they run only when relevant files change.
  *Why:* mypy needs to see the whole project, not just the files in the commit.
- **Prettier runs as a local check hook** on frontend changes (`prettier --check`); `make format` fixes what it reports. List `pnpm-lock.yaml` and build output in `frontend/.prettierignore`. *Why:* without it, bad frontend formatting is committed and only shows up in `make check`.
- Hooks must never install packages or generate lockfiles during a commit.
- Add `pre-commit` to dev dependencies. `make hooks` runs `uv run --directory backend --locked pre-commit install --install-hooks`; `make pre-commit` runs `pre-commit run --all-files` the same way (drop `--directory backend` in a library). Document both in the README.
- Keep fast checks (format, lint, types, secrets) in the commit workflow. The full deterministic suite runs in `make check` and CI; infrastructure and external-service tests stay explicit.
  *Why:* slow commits make people bypass hooks.

## GitHub Actions and Dependabot

Add these when the repo is on GitHub. Start from [../assets/github-ci.example.yaml](../assets/github-ci.example.yaml) and [../assets/dependabot.example.yaml](../assets/dependabot.example.yaml).

- **CI runs only on pushes to `main`** (`on: push: branches: [main]`), which includes merged PRs. Do not add `pull_request`, other branches or a schedule. *Owner's choice:* feature and testing branches never start a run.
- The trade-off: CI reports a problem after it reaches `main`, not before. So run `make check` locally before merging, including for Dependabot PRs, and do not make this workflow a required PR check (it would never report).
- CI runs `make setup` and `make check`, not its own list of commands. *Why:* CI and laptops cannot drift apart.
- Give the workflow `permissions: contents: read`, a timeout, and no real secrets. Pin each action to a full commit SHA with the version in a comment. *Why:* a tag can be moved to malicious code; a SHA cannot.
- CI checks only. It never deploys unless the user asks.
- **Dependabot** opens weekly update PRs, with minor and patch updates grouped to limit noise. Never auto-merge them. When it updates Black in `uv.lock`, update the Black hook's `rev` to match.
