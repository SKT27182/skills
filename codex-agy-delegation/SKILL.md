---
name: codex-agy-delegation
description: Use when the user asks to use Codex (codex CLI) or Antigravity (agy) for a task, review or second opinion, to have either one act as a sub-agent or take a follow-up, or to check whether a Codex or Antigravity run is stuck or read its remaining quota, including when the skill is called with words like "quota remaining", "quota left" or "when does my quota reset" (an overview of Codex, Antigravity and Claude). Do not use unless the user asked for one of these tools or about their quota.
---

# Delegating to Codex and Antigravity

Each task runs the tool's own interactive screen in a terminal the user can watch, inside
a separate Git worktree of the project. `scripts/delegate.py` (macOS) checks quota, makes
the worktree, starts the tool, watches it and shows what it changed. Do not start `codex`
or `agy` by hand.

```bash
D="<this skill's folder>/scripts/delegate.py"   # then: python3 "$D" <command>
```

## Hard rules

1. **Only when the user asks** for Codex or Antigravity. A request covers the work it was
   made for, not later work. "Use a sub-agent" alone is not a request for these tools.
2. **Nothing reaches the project unreviewed.** Helpers work in a worktree; only `apply`,
   after your review, brings changes over.
3. **Never redo a stuck or failed task yourself, or hand it to the other tool, without
   asking.**
4. **Never add `--dangerously-*` flags** or bypass a sandbox to get a task through. Never
   answer a tool's approval prompt for the user.
5. **`--approved` only after the user says yes** to the tasks it is used for.
6. **Never use a Codex reset. Never.** Do not redeem or trigger one by any command, API
   call or the app, even if asked. Only the user does that; you tell them when.

## Which tool

- **Codex:** whatever the user asks it to do.
- **Antigravity:** only small, precise tasks. All must hold: one clear outcome; the files
  named up front (about three at most); a result you can check quickly; no design
  decisions. If asked for something broader, say it does not fit and ask whether to split
  it or use Codex.

## Quota overview

Asked about quota, run `python3 "$D" quota` and show its table and the lines under it as
printed. It starts nothing, needs no approval and spends no quota. Do not rebuild the table
yourself. It covers Codex, Antigravity and Claude. Claude's figures come from the `claude`
command line tool's own account, are for information, and never affect delegated tasks.

The script decides the reset advice. Whenever a `quota`, `prepare` or `watch` output has
one of these lines, put it at the top of your reply:

| Codex weekly left | Line | Meaning |
|---|---|---|
| 5% or less | `WARNING:` | Warn the user |
| 2% or less | `RESET NOW:` | Tell the user to use a free reset themselves (rule 6) |

The 5-hour window never calls for a reset: the user waits for it to refill.

## Quota before a task

Check `quota` before planning several tasks. The window with less left sets the band.

| Left | Band | What to do |
|---|---|---|
| 30% or more | `ok` | Run normally, in parallel if useful |
| 10% to under 30% | `low` | At most two tasks, one at a time. Say which one or two you are running, and in the same message ask how to do the rest |
| Under 10% | `ask` | Ask before running anything |
| Unreadable | `unknown` | Say so and ask before running |

When asking, give the reset time and the choices: wait for the reset, you do it, a Claude
sub-agent, or the other tool (Antigravity only if the task fits). `prepare` and `followup`
exit `3` when they need that yes. When naming an `agy` model, pass `--model` to `quota`
and `prepare` alike.

## Before delegating

What a helper reads is sent to OpenAI or Google. The worktree protects the project's files
from edits; it does not stop a helper reading other files on the machine. **If the project
holds private or personal data, or promises local-only processing, ask first.**

Codex is confined by its sandbox: writes only in the worktree and temporary folders (none
in `read` mode, and no temporary folders when the project is in one), and more only if the
user approves in the terminal. **MCP servers, apps and plugins set up in the user's Codex
run outside that sandbox** and could change files anywhere they can reach. If that matters,
ask first.

Antigravity has no such sandbox. It is given the worktree as its workspace and told to
work there; in `edit` mode it changes files in its workspace without asking and, unless
the user's own Antigravity settings allow more, asks in the terminal before changing any
other file. **The worktree is inside the project**, so the project's own files sit just
outside it: nothing in this skill stops Antigravity from changing them if the user approves
such a prompt. Tell the user to decline any Antigravity prompt to change a file outside
`.worktrees/<id>`.

The worktree holds the project's current files, uncommitted and untracked ones included,
but no ignored files (`.env`, `node_modules`, virtual environments, data) and no
submodules. If the task needs one, say so in the brief or ask the user. A folder without
Git, or without a commit, gets a private copy in place of a worktree.

## Running a task

1. Write a brief to a scratch file:

   ```markdown
   Goal: <one or two sentences>
   Files: <paths to read or change>
   Constraints: <what must not change; no network or installs unless needed>
   Done when: <observable result>
   Check with: <exact command>
   Report: <what to say at the end, including anything not verified>
   ```

2. Prepare it (`--mode read` for reviews and questions, `--mode edit` for changes). `--dir`
   is the project folder or a subfolder of it, never a run's worktree:

   ```bash
   python3 "$D" prepare codex --mode edit --dir <project folder> --brief <brief.md>
   ```

3. Open the `launch` line it prints in a terminal the user can watch. With a terminal tool
   (in the Claude desktop app, `run_in_terminal`), run it with the project folder as `cwd`
   and a short title, and tell the user which tab to watch. Without one, give the user the
   line to run themselves.
4. Run the `watch` line with your shell tool's background option, so you are told when it
   exits. No `nohup`, trailing `&` or wait loops of your own.

The user may need to answer prompts in that terminal, for example to trust a new folder or
approve a command. Codex asks to trust each new worktree, and its prompt says the choice
applies to the repository root: trusting it trusts the project itself. Models and effort stay on each tool's own settings unless the user
names one (`--model`).

**Parallel tasks** each get their own worktree and terminal tab. Review and apply them one
at a time.

## When `watch` exits

It only reports. It never stops the tool.

| Status | Meaning | Next |
|---|---|---|
| `finished` | The turn ended with an answer | Review. A `NOTE:` that an edit task changed no files means the answer may say it was blocked |
| `quiet` | No new session record for 10 minutes | Tell the user: it may be waiting for approval, or stuck. If they want to wait, `watch` again |
| `not_started` | No session after 3 minutes | Ask the user to check the terminal for a prompt, then `watch` again |
| `closed` | The tool was closed before finishing | Report and ask |
| `aborted` | The turn was interrupted | Report and ask |
| `failed` | The tool could not start | Read the error, report and ask |

While a Codex sub-agent works, only sub-agents' records count, so a silent sub-agent shows
as `quiet` even though the main agent keeps waiting. A long command that prints nothing can
also look quiet: raise `--quiet-minutes`.

"Report" means: what happened, what the worktree holds, the quota and reset time, and the
choices for continuing.

## Follow-ups

The tool stays open after it finishes, so the user can type a follow-up there; run `watch`
again if you need to know when it ends. To send one yourself, the tool must be closed: ask
the user to quit it (or close a tab you opened that they have not typed in), then

```bash
python3 "$D" followup <id> --brief <follow-up.md>
```

and run its `launch` and `watch` lines as before. It resumes the same session in the same
worktree, so the helper keeps its context.

## Review

Do this for every result.

**Changes** (`--mode edit`):

1. Read the whole patch, not the helper's summary. Also check any "new ignored files"
   line: those stay only in the worktree.
2. Check it stays inside the brief. Look closely at new scripts, config, hooks, symlinks
   and dependencies.
3. Check claims against the code. After reading the patch, run the tests or build.
4. Fix or drop wrong parts by editing files in the worktree, then `changes <id>` and read
   the new patch. **Never run `git` inside the worktree**: use `changes`.
5. `apply <id>`. It applies only the patch last shown by `watch` or `changes`: if the
   worktree changed since, it refuses and prints the new list; read the new patch and
   apply again. It also refuses if the changes no longer apply cleanly, for example after
   another task's changes touched the same lines, and never stages or commits. Re-run the
   tests in the project.
6. Tell the user which tool did what, what you changed or rejected, and what is
   unverified.

Apply the work of a task that did not finish only if the user agrees.

**Findings and answers** (`--mode read`): check each against the source. Label what you
could not check, say what you rejected, and report if a read-only task changed files.

## Cleaning up

When no more follow-ups are expected, have the tool closed and run `finish <id>`. It
removes the worktree and keeps the record, patches and answers. It refuses while anything
is unapplied (`--discard` only after the user agrees to lose it), and while another
worktree is inside this one.

## Commands

Exit codes: `0` ok, `1` watch ended without finishing, `2` bad input, `3` needs approval,
`4` refused.

| Command | Purpose |
|---|---|
| `quota [codex\|agy\|claude] [--model M] [--json]` | Table of every window, reset times, bands, free resets and warnings |
| `prepare <tool> --mode read\|edit --dir DIR --brief FILE` | Check quota, make the worktree |
| `launch <id>` | Start the tool; run in a terminal |
| `watch <id> [--quiet-minutes N] [--startup-minutes N]` | Wait for the end or for silence |
| `changes <id>` | Refresh and list what changed |
| `apply <id>` | Bring reviewed changes into the project |
| `followup <id> --brief FILE` | Another task for the same session |
| `finish <id> [--discard]` | Remove the worktree |
| `status [--json]` | Runs, their worktrees, open or closed |

Records are kept in `~/.cache/codex-agy-delegation/runs/<id>/`. Worktrees are in the
project's `.worktrees/` folder, which Git is told to ignore.
