# Skills

Personal [Cursor Agent Skills](https://cursor.com/docs/skills) library. Install with `npx skills` — no manual symlinks needed.

## Commands

### Install interactively (recommended)

Run this and follow the prompts — no flags needed beyond `-g` for global install:

```bash
npx skills add SKT27182/skills -g
```

The CLI will ask you to:

1. **Select skills** — pick one or more (`codebase-dossier`, `interactive-article-skill`, `proton-drive-cli`, `project-setup`, etc.). Use **space** to toggle, **enter** to confirm.
2. **Select agents** — choose **Cursor** (and any other tools you use). **Space** to select, **enter** to confirm.
3. **Install method** — **Symlink** (recommended; easy updates) or **Copy** (if symlinks cause issues). This step may be skipped when only one target folder is used.

When it finishes, restart Cursor or start a new Agent chat. Check **Customize → Skills** to confirm they appear.

For project-only install (current directory), omit `-g`:

```bash
npx skills add SKT27182/skills
```

### List available skills

```bash
npx skills add SKT27182/skills --list
```

### Install all skills (global, Cursor)

```bash
npx skills add SKT27182/skills --all -a cursor -g -y
```

### Install all skills (current project only)

```bash
npx skills add SKT27182/skills --all -a cursor -y
```

### Install one skill

```bash
npx skills add SKT27182/skills --skill codebase-dossier -a cursor -g -y
npx skills add SKT27182/skills --skill interactive-article-skill -a cursor -g -y
npx skills add SKT27182/skills --skill proton-drive-cli -a cursor -g -y
npx skills add SKT27182/skills --skill codex-agy-delegation -a claude-code -g -y
npx skills add SKT27182/skills --skill project-setup -a claude-code -g -y
```

### Install from a local clone (while developing this repo)

```bash
git clone https://github.com/SKT27182/skills.git ~/skills
cd ~/skills
npx skills add . --all -a cursor -g -y --full-depth
```

### Update / re-sync from a local clone

`npx skills update` only refreshes skills installed from a **remote** source (e.g. GitHub). After you edit skills in this repo (including local-only / gitignored ones), re-install from `.` to push changes into `~/.agents/skills/` and Cursor:

```bash
cd /path/to/skills   # this repo

# One skill, global, Cursor
npx skills add . --skill interactive-article-skill -a cursor -g -y

# All skills in this repo, global, Cursor
npx skills add . --all -a cursor -g -y

# All skills, every detected agent (not just Cursor)
npx skills add . -g -y --all

# Project-only (current directory), not global
npx skills add . --skill interactive-article-skill -a cursor -y
```

### List installed skills

```bash
npx skills list -g
```

In Cursor: **Customize → Skills**.

### Use a skill

```text
/codebase-dossier
/interactive-article-skill
/proton-drive-cli
/codex-agy-delegation
/project-setup
/cloud-runs
```

Or type `@` in Agent chat to attach a skill. The agent can also auto-apply it when your request matches its description.

### Update installed skills (remote / GitHub)

For skills installed from `SKT27182/skills` on GitHub:

```bash
npx skills update -g -y
```

This does **not** pick up local-only edits. Use **Update / re-sync from a local clone** above instead.

### Remove a skill

```bash
npx skills remove codebase-dossier -g -a cursor -y
npx skills remove interactive-article-skill -g -a cursor -y
npx skills remove proton-drive-cli -g -a cursor -y
npx skills remove codex-agy-delegation -g -a claude-code -y
npx skills remove project-setup -g -a claude-code -y
```

### Add a new skill to this repo

```bash
cd ~/skills
npx skills init my-new-skill
git add my-new-skill && git commit -m "add my-new-skill" && git push
```

Others can then install it with:

```bash
npx skills add SKT27182/skills --skill my-new-skill -a cursor -g -y
```

### Search the public skills registry

```bash
npx skills find "interactive article"
npx skills find codebase
```

---

## Skills

### codebase-dossier

Guides the agent through building a multi-chapter Markdown dossier for an agentic AI codebase: product overview, backend and frontend deep dives, data model, infra, security, testing, interview prep, and open risks. Output includes Mermaid diagrams, an evidence map (confirmed vs inferred vs unknown), and optional MkDocs site generation with `make serve`, `make consolidate`, and `make pdf`. Use when you need a codebase understanding report, architecture dossier, onboarding guide, or interview preparation material for a Python + TypeScript/Vite project.

### interactive-article-skill

Produces polished, single-page technical HTML articles with real interactive widgets (quizzes, flashcards, steppers, comparison sliders/tabs, and formula-backed range sliders). Ships templates, base CSS/JS, bootstrap and merge scripts, and strict editorial rules for concise, accurate prose. Use when you want a standalone educational webpage, visual walkthrough, or interactive tutorial instead of plain Markdown.

`codebase-dossier` and `interactive-article-skill` are adapted from [Hari31416/skills](https://github.com/Hari31416/skills).

### proton-drive-cli

Operates on Proton Drive using the official `proton-drive` CLI only — auth, list, upload, download, trash, sharing, and `--json` scripting. Covers multi-account cache isolation via `PROTON_DRIVE_CACHE_DIR`, change-detection sync patterns, conflict strategies, and companion sync-repo layout. Invoke explicitly with `/proton-drive-cli` (`disable-model-invocation` is set). Use when automating Proton Drive, building sync scripts, or troubleshooting proton-drive commands.

### codex-agy-delegation

Lets Claude Code delegate to the Codex CLI or Antigravity (`agy`) when you ask for it. A bundled script checks the 5-hour and weekly quota first, then runs the tool's own interactive screen in a terminal you can watch, inside a separate Git worktree of your project. Follow-ups keep the tool's context, and changes reach your project only after review. It reports a run that goes quiet. macOS only; made for Claude Code (`-a claude-code`). Ask it for "quota remaining" to get one table of the Codex, Antigravity and Claude 5-hour and weekly limits, with warnings when the Codex weekly limit runs low; it never uses a Codex reset itself. Tests: `python3 -m unittest discover -s codex-agy-delegation/tests`.

### project-setup

Sets up or audits a project my way. It first asks the project type (full-stack by default, API only, or library/CLI), then applies one stack: uv, FastAPI and Pydantic, React/Vite/TypeScript, PostgreSQL with Alembic and a migration/app role split, generated private `.env` config, a fixed Makefile command set, JSON logging, pre-commit hooks and a containerized production config written from day one. Review mode audits an existing project and reports gaps without editing it. Every rule in the skill states its reason. Use when starting a new project or checking an existing project's setup.

### cloud-runs

Runs a project's training script on **Kaggle** (default, fire-and-forget) or **Colab** (supervised VM) from the terminal, with one command shape and one per-project `compute.toml`; your script just reads `INPUT_DIR`, writes `OUT_DIR` and ends with `run_summary.json`. Uses only the official `kaggle` and `colab` CLIs through `uvx` (pinned), plus small stdlib-only helper scripts: allowlisted deterministic staging and hashing, private Kaggle datasets for code and data, a plan digest you must approve before every run push, chunked checkpoint transfer with checksums on Colab, and a per-run receipt (hardware, versions, digests, output hashes, GPU hours). Everything is private, no secrets are used remotely, and cancel/delete always need a `--yes`. Works on macOS and Ubuntu. Invoke with `/cloud-runs`; start with `references/setup.md` and `references/walkthrough.md`.
