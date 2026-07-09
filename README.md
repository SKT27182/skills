# Skills

Personal [Cursor Agent Skills](https://cursor.com/docs/skills) library. Install with `npx skills` — no manual symlinks needed.

## Commands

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
```

### Install from a local clone (while developing this repo)

```bash
git clone https://github.com/SKT27182/skills.git ~/skills
cd ~/skills
npx skills add . --all -a cursor -g -y --full-depth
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
```

Or type `@` in Agent chat to attach a skill. The agent can also auto-apply it when your request matches its description.

### Update installed skills

```bash
npx skills update -g -y
```

### Remove a skill

```bash
npx skills remove codebase-dossier -g -a cursor -y
npx skills remove interactive-article-skill -g -a cursor -y
npx skills remove proton-drive-cli -g -a cursor -y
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

### proton-drive-cli

Operates on Proton Drive using the official `proton-drive` CLI only — auth, list, upload, download, trash, sharing, and `--json` scripting. Covers multi-account cache isolation via `PROTON_DRIVE_CACHE_DIR`, change-detection sync patterns, conflict strategies, and companion sync-repo layout. Invoke explicitly with `/proton-drive-cli` (`disable-model-invocation` is set). Use when automating Proton Drive, building sync scripts, or troubleshooting proton-drive commands.


`codebase-dossier` and `interactive-article-skill` are adapted from [Hari31416/skills](https://github.com/Hari31416/skills).