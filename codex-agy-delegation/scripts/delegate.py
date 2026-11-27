#!/usr/bin/env python3
"""Delegate a task to Codex or Antigravity (agy), live in a terminal, on a separate worktree.

Commands: quota, prepare, launch, watch, changes, apply, followup, finish, status.
Python standard library only.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import secrets
import shlex
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

TOOLS = ("codex", "agy")  # what a task can be delegated to
QUOTA_TOOLS = (*TOOLS, "claude")  # Claude's own quota is only shown
BINARY_OVERRIDES = {"codex": "CODEX_BIN", "agy": "AGY_BIN", "claude": "CLAUDE_BIN"}
# Variables that tie a child process to the Claude session running this script.
CLAUDE_SESSION_VARS = ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_CODE_MESSAGING",
                       "CLAUDE_CODE_SESSION", "CLAUDE_CODE_CHILD", "CLAUDE_CODE_HOST")
CLAUDE_LINE = re.compile(r"Current (?:session|week \((?P<group>.+?)\)):\s*"
                         r"(?P<used>\d+(?:\.\d+)?)% used(?:.*?\bresets\s+(?P<reset>.+))?")
CLAUDE_RESET = re.compile(r"(?:(?P<month>[a-z]{3}) (?P<day>\d{1,2})(?:, (?P<year>\d{4}))? at )?"
                          r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?(?P<half>[ap]m) "
                          r"\((?P<zone>[^)]+)\)", re.IGNORECASE)
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
APP_CODEX = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex")

# Quota bands, in percent left on whichever window has less.
OK_LEFT = 30
LOW_LEFT = 10
LOW_RUN_CAP = 2
RESET_WARN_LEFT = 5  # Codex weekly percent left at which the user is warned
RESET_NOW_LEFT = 2  # and at which they are told to use a free reset themselves
QUIET_MINUTES = 10  # without a new session record, tell the user
STARTUP_MINUTES = 3
AGY_SETTLE = 5  # seconds an Antigravity answer must stay last to count as finished
POLL_SECONDS = 1  # how often `watch` looks at the session records


# ---------------------------------------------------------------- quota

@dataclass
class Window:
    name: str  # "5h" or "weekly"
    left: float  # percent left
    resets_at: str  # ISO 8601, UTC
    group: str = ""  # which models it covers, in the overview


@dataclass
class Quota:
    tool: str
    windows: list = field(default_factory=list)  # what decides the band
    error: str | None = None
    detail: list = field(default_factory=list)  # every window of every model group
    free_resets: list = field(default_factory=list)  # expiry of each unused Codex reset
    blocked: bool = False  # the tool says no usage is allowed right now

    @property
    def left(self) -> float | None:
        return min((w.left for w in self.windows), default=None)

    @property
    def band(self) -> str:
        left = self.left
        if left is None:
            return "unknown"
        if left >= OK_LEFT:
            return "ok"
        return "low" if left >= LOW_LEFT else "ask"

    @property
    def five_hour_reset(self) -> str | None:
        return next((w.resets_at for w in self.windows if w.name == "5h"), None)

    def report(self) -> dict:
        return {"tool": self.tool, "band": self.band, "left": self.left,
                "error": self.error, "windows": [asdict(w) for w in self.windows],
                "detail": [asdict(w) for w in self.detail], "free_resets": self.free_resets}


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def window_name(minutes: int | None) -> str:
    """Only a window of exactly one week may be called weekly: reset advice relies on it."""
    if minutes == 10080:
        return "weekly"
    if minutes == 300:
        return "5h"
    return f"{minutes // 60}h" if minutes else "unknown"


def codex_detail(result: dict) -> list[Window]:
    """Every limit in the reply; the overview shows more than what decides the band."""
    limits = result.get("rateLimitsByLimitId") or {"codex": result.get("rateLimits") or {}}
    detail = []
    for limit_id, limit in sorted(limits.items(), key=lambda item: item[0] != "codex"):
        group = "All models" if limit_id == "codex" else limit.get("limitName") or limit_id
        for key in ("primary", "secondary"):
            entry = limit.get(key) or {}
            used, minutes, reset = (entry.get(k) for k in
                                    ("usedPercent", "windowDurationMins", "resetsAt"))
            if used is None:
                continue
            detail.append(Window(window_name(minutes), max(0, 100 - used),
                                 iso(reset) if reset else "", group))
    return detail


def parse_codex_quota(result: dict) -> Quota:
    windows = []
    limits = result.get("rateLimits") or {}
    for key in ("primary", "secondary"):
        entry = limits.get(key)
        if not entry:
            continue
        name = window_name(entry.get("windowDurationMins"))
        reset = entry.get("resetsAt")
        windows.append(Window(name, max(0, 100 - entry["usedPercent"]),
                              iso(reset) if reset else ""))
    blocked = result.get("ordinaryUsageAllowed") is False
    if blocked:
        windows = [Window(w.name, 0, w.resets_at) for w in windows] or [Window("5h", 0, "")]
    error = None if windows else "no rate limit windows in the reply"
    # `availableCount` is the real number; the list may be missing, short or undated.
    resets = result.get("rateLimitResetCredits") or {}
    listed = [c for c in resets.get("credits") or [] if c.get("status") == "available"]
    count = resets.get("availableCount")
    count = len(listed) if count is None else int(count)
    dated = sorted(iso(c["expiresAt"]) for c in listed if c.get("expiresAt"))[:count]
    free = dated + [""] * (count - len(dated))  # only dates: IDs are never kept
    return Quota("codex", windows, error, codex_detail(result), free, blocked)


def parse_agy_quota(text: str, model: str | None) -> Quota:
    wanted = None
    if model and model.startswith("gemini"):
        wanted = "Gemini Models"
    elif model and model.startswith(("claude", "gpt")):
        wanted = "Claude and GPT models"
    lowest: dict[str, Window] = {}
    groups: dict[str, list[Window]] = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) != 4:
            continue
        group, label, percent, reset = parts
        name = "5h" if label.startswith("Five Hour") else "weekly" if label.startswith("Weekly") else None
        try:
            left = float(percent.rstrip("%"))
        except ValueError:
            continue
        if not name:
            continue
        short = re.sub(r"\s+models$", "", group.strip(), flags=re.IGNORECASE)
        groups.setdefault(short, []).append(Window(name, left, reset.strip(), short))
        if wanted and group != wanted:
            continue
        if name not in lowest or left < lowest[name].left:
            lowest[name] = Window(name, left, reset.strip())
    error = None if lowest else "no quota lines in the reply"
    detail = [w for members in groups.values()
              for w in sorted(members, key=lambda w: w.name != "5h")]
    return Quota("agy", list(lowest.values()), error, detail)


def version_key(text: str) -> tuple:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)(-\S+)?", text)
    if not match:
        return (0, 0, 0, 0, ())
    pre = match.group(4)
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)),
            0 if pre else 1, tuple(int(n) for n in re.findall(r"\d+", pre or "")))


def find_binary(tool: str) -> str:
    override = os.environ.get(BINARY_OVERRIDES[tool])
    if override:
        return override
    candidates = [shutil.which(tool)]
    if tool == "codex" and APP_CODEX.exists():
        candidates.append(str(APP_CODEX))
    candidates = [c for c in candidates if c]
    if not candidates:
        raise FileNotFoundError(f"{tool} is not installed")
    if len(candidates) == 1:
        return candidates[0]

    def version(path):
        try:
            done = subprocess.run([path, "--version"], stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            return version_key("")
        return version_key(done.stdout)

    return max(candidates, key=version)


def kill_group(pgid: int, sig: int = signal.SIGKILL) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def codex_rate_limits(binary: str, timeout: float) -> dict:
    """Ask `codex app-server` for the account's limits. Sends no prompt."""
    proc = subprocess.Popen([binary, "app-server"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            bufsize=0, start_new_session=True)
    deadline = time.monotonic() + timeout
    buffer = b""

    def send(message):
        proc.stdin.write((json.dumps(message) + "\n").encode())

    def reply(wanted):
        nonlocal buffer
        while True:
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict) and message.get("id") == wanted:
                    if "result" not in message:
                        raise RuntimeError(f"codex app-server: {message.get('error')}")
                    return message["result"]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("codex app-server did not answer in time")
            if select.select([proc.stdout], [], [], remaining)[0]:
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    raise RuntimeError("codex app-server closed without answering")
                buffer += chunk

    try:
        send({"id": 1, "method": "initialize",
              "params": {"clientInfo": {"name": "delegate", "version": "1.0"}}})
        reply(1)
        send({"method": "initialized"})
        send({"id": 2, "method": "account/rateLimits/read"})
        return reply(2)
    finally:
        kill_group(proc.pid)
        proc.wait()
        for stream in (proc.stdin, proc.stdout):
            try:
                stream.close()
            except OSError:
                pass


def command_output(argv: list[str], timeout: float, env: dict | None = None) -> str:
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, env=env,
                            cwd=tempfile.gettempdir(), start_new_session=True)
    try:
        out, _ = proc.communicate(timeout=timeout)
    finally:
        kill_group(proc.pid)
        proc.wait()
        proc.stdout.close()
    return out


def agy_usage(binary: str, timeout: float) -> str:
    """Run agy's local /usage command. Sends no prompt to a model."""
    out = command_output([binary, "-p", "/usage", "--output-format", "json",
                          "--print-timeout", "40s"], timeout)
    return json.loads(out)["response"]


def claude_usage(binary: str, timeout: float) -> str:
    """Run Claude Code's local /usage command. Raises if a model answered instead."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(CLAUDE_SESSION_VARS)}
    reply = json.loads(command_output(
        [binary, "-p", "/usage", "--output-format", "json", "--no-session-persistence",
         "--safe-mode", "--strict-mcp-config", "--tools", ""], timeout, env))
    if reply.get("num_turns") or reply.get("total_cost_usd"):
        raise RuntimeError("the usage command was answered by a model")
    return reply["result"]


def claude_reset(words: str, now: float) -> str:
    """ISO time for "Nov 27 at 4:10pm (Area/City)"; unfamiliar words stay as they are."""
    match = CLAUDE_RESET.fullmatch(words)
    if not match:
        return words
    try:
        here = datetime.fromtimestamp(now, ZoneInfo(match["zone"]))
        hour = int(match["hour"]) % 12 + (12 if match["half"].lower() == "pm" else 0)
        when = here.replace(hour=hour, minute=int(match["minute"] or 0), second=0, microsecond=0)
        if match["month"]:
            when = when.replace(year=int(match["year"] or here.year),
                                month=MONTHS.index(match["month"].title()) + 1,
                                day=int(match["day"]))
            if not match["year"] and when < here - timedelta(days=180):
                when = when.replace(year=when.year + 1)
        elif when <= here:
            when += timedelta(days=1)
    except (ValueError, KeyError):  # an unknown time zone is a KeyError
        return words
    return iso(when.timestamp())


def parse_claude_usage(text: str, now: float) -> Quota:
    """Only the limit lines are read; the rest of the report is about local activity."""
    detail = []
    for line in text.splitlines():
        match = CLAUDE_LINE.fullmatch(line.strip())
        if not match:
            continue
        group = match["group"]
        name = "weekly" if group else "5h"
        if not group or group.lower() == "all models":
            group = "All models"
        reset = claude_reset(match["reset"].strip(), now) if match["reset"] else ""
        detail.append(Window(name, max(0, 100 - float(match["used"])), reset, group))
    windows = [w for w in detail if w.group == "All models"]
    first = next(iter(text.strip().splitlines()), "")[:120]
    error = None if windows else f"no usage limits in the reply: {first}"
    return Quota("claude", windows, error, detail)


def read_quota(tool: str, model: str | None = None, timeout: float = 60) -> Quota:
    try:
        binary = find_binary(tool)
        if tool == "codex":
            return parse_codex_quota(codex_rate_limits(binary, timeout))
        if tool == "claude":
            return parse_claude_usage(claude_usage(binary, timeout), time.time())
        return parse_agy_quota(agy_usage(binary, timeout), model)
    except Exception as error:  # an unreadable quota must never crash the caller
        return Quota(tool, [], f"{type(error).__name__}: {error}")


def gate(quota: Quota, prior_low_runs: int, low_run_active: bool, approved: bool) -> str | None:
    """Why a run must not start without the user's yes, or None."""
    if approved or quota.band == "ok":
        return None
    if quota.band == "unknown":
        return f"{quota.tool} quota could not be read ({quota.error})"
    if quota.band == "ask":
        return f"only {quota.left:g}% of {quota.tool} quota is left"
    if low_run_active:
        return f"{quota.tool} quota is low ({quota.left:g}% left) and another run is active"
    if prior_low_runs >= LOW_RUN_CAP:
        return (f"{quota.tool} quota is low ({quota.left:g}% left) and "
                f"{LOW_RUN_CAP} runs were already used in this 5-hour window")
    return None


def local_time(text: str) -> str:
    try:
        return datetime.fromtimestamp(parse_iso(text)).astimezone().strftime("%d %b %H:%M %Z")
    except ValueError:
        return text or "unknown"


def describe(quota: Quota) -> str:
    if quota.left is None:
        return f"{quota.tool}: unknown ({quota.error})"
    lines = [f"{quota.tool}: {quota.band} ({quota.left:g}% left)"]
    lines += [f"  {w.name:<6} {w.left:g}% left, resets {local_time(w.resets_at)}"
              for w in quota.windows]
    return "\n".join([*lines, *reset_advice(quota, time.time())])


def expiry_words(free_resets: list[str]) -> str:
    dated = [local_time(when) for when in free_resets if when]
    undated = len(free_resets) - len(dated)
    words = [f"expiring {', '.join(dated)}"] if dated else []
    if undated:
        words.append(f"{undated} with no expiry date given")
    return "; ".join(words)


def reset_advice(quota: Quota, now: float) -> list[str]:
    """What to tell the user about Codex's free resets. Only the user may use one."""
    if quota.tool != "codex":
        return []
    figures = {w.name: w for w in quota.detail if w.group == "All models"}
    weekly, five = figures.get("weekly"), figures.get("5h")

    def refill(window):
        return f"{local_time(window.resets_at)}, in {time_until(window.resets_at, now)}"

    if weekly and weekly.left <= RESET_WARN_LEFT:
        state = f"Codex weekly quota is down to {weekly.left:g}% (refills {refill(weekly)})."
        count = len(quota.free_resets)
        if not count:
            return [f"WARNING: {state} No free reset is available, so wait for the refill."]
        first = quota.free_resets[0]  # dated resets come first
        have = (f"{count} free reset{'s' if count > 1 else ''} available, "
                + (f"the first expiring {local_time(first)}" if first
                   else "with no expiry date given"))
        if weekly.left <= RESET_NOW_LEFT:
            return [f"RESET NOW: {state} You have {have}. Use one yourself in the Codex app "
                    "(Usage, then \"Use reset\"). This skill never uses a reset."]
        return [f"WARNING: {state} You have {have}. Use one yourself once weekly reaches "
                f"{RESET_NOW_LEFT}%. This skill never uses a reset."]
    if five and five.left <= RESET_WARN_LEFT:
        return [f"Codex 5-hour window is at {five.left:g}%: wait, it refills {refill(five)}. "
                "Do not spend a reset on it."]
    return []


TITLES = {"codex": "Codex", "agy": "Antigravity", "claude": "Claude"}
MEANING = {"ok": "runs start normally",
           "low": "at most two runs per 5-hour window, one at a time",
           "ask": "your yes is needed before any run",
           "unknown": "could not be read, so your yes is needed before a run"}


def time_until(resets_at: str, now: float) -> str:
    try:
        seconds = parse_iso(resets_at) - now
    except ValueError:
        return "unknown"
    if seconds <= 0:
        return "now"
    days, minutes = divmod(int(seconds // 60), 24 * 60)
    hours, minutes = divmod(minutes, 60)
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m"


def overview(quotas: list[Quota], now: float) -> str:
    """Every window of every tool as a Markdown table, then what it means for runs."""
    lines = [f"Quota as of {local_time(iso(now))}", "",
             "| Tool | Models | Window | Left | Used | Resets at | Resets in |",
             "|---|---|---|---|---|---|---|"]
    notes = []
    for quota in quotas:
        title = TITLES[quota.tool]
        windows = quota.detail or quota.windows
        for w in windows:
            length = {"weekly": "Weekly", "unknown": "Unknown"}.get(w.name, f"{w.name[:-1]} hours")
            lines.append(f"| {title} | {w.group or '—'} | {length} | {w.left:g}% | "
                         f"{100 - w.left:g}% | {local_time(w.resets_at)} | "
                         f"{time_until(w.resets_at, now)} |")
        if not windows:
            lines.append(f"| {title} | — | — | unreadable | — | — | — |")
        reason = f" ({quota.error})" if quota.error else ""
        if quota.blocked:
            reason += f" ({title} is not allowing usage right now)"
        meaning = ("shown for information; it does not affect delegated runs"
                   if quota.tool == "claude" else f"{quota.band} — {MEANING[quota.band]}")
        notes.append(f"- {title}: {meaning}{reason}")
        if quota.free_resets:
            notes.append(f"- {title} free resets: {len(quota.free_resets)} "
                         f"({expiry_words(quota.free_resets)}). This skill never uses one.")
    advice = [line for quota in quotas for line in reset_advice(quota, now)]
    return "\n".join([*lines, "", *notes, *(["", *advice] if advice else [])])


# ---------------------------------------------------------------- folders

CACHE_NAMES = ("node_modules", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache",
               ".ruff_cache")
SKIP_NAMES = (".env*", *CACHE_NAMES)  # not copied from, or patched into, a folder without Git
WORKTREES = ".worktrees"  # inside the project, hidden from Git


@dataclass
class Workspace:
    root: Path  # top of the helper's worktree or copy
    cwd: Path  # where the helper starts, mirrors the source subfolder
    source_root: Path  # where a patch is applied
    worktree: bool  # a Git worktree of the project, as opposed to a private copy


def home_dir() -> Path:
    return Path(os.environ.get("DELEGATE_HOME") or "~/.cache/codex-agy-delegation").expanduser().resolve()


def run_git(*args, cwd: Path) -> bytes:
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")}
    done = subprocess.run(["git", *map(str, args)], cwd=cwd, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True)
    if done.returncode:
        raise RuntimeError(f"git {args[0]} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def git_paths(*args, cwd: Path) -> list[str]:
    return [os.fsdecode(p) for p in run_git(*args, cwd=cwd).split(b"\0") if p]


def git_toplevel(folder: Path) -> Path | None:
    try:
        out = run_git("rev-parse", "--show-toplevel", cwd=folder)
    except RuntimeError:
        return None
    return Path(os.fsdecode(out.rstrip(b"\n"))).resolve()


def remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def overlay(source: Path, work: Path) -> None:
    """Make the clone's files match the source's uncommitted state."""
    deleted = set(git_paths("ls-files", "-z", "--deleted", cwd=source))
    wanted = set(git_paths("ls-files", "-z", "-co", "--exclude-standard", cwd=source)) - deleted
    # Removals first, so a committed symlink never receives a copied file.
    for name in set(git_paths("ls-files", "-z", cwd=work)) - wanted:
        remove_path(work / name)
    for name in sorted(wanted):
        src, dst = source / name, work / name
        if not os.path.lexists(src) or (src.is_dir() and not src.is_symlink()):
            continue  # submodules and nested repositories are not copied
        # A committed link or file where the source now has a folder goes first: writing
        # through a link could change the project itself.
        parent = work
        for part in Path(name).parts[:-1]:
            parent = parent / part
            if parent.is_symlink() or (os.path.lexists(parent) and not parent.is_dir()):
                parent.unlink()
        if os.path.lexists(dst):
            remove_path(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst, follow_symlinks=False)


def retarget_symlinks(work: Path, source_root: Path) -> None:
    """Point absolute links into the source at the copy instead."""
    for folder, dirs, files in os.walk(work):
        if ".git" in dirs:
            dirs.remove(".git")
        for name in dirs + files:
            link = Path(folder) / name
            if not link.is_symlink() or not os.path.isabs(os.readlink(link)):
                continue
            target = Path(os.path.realpath(os.readlink(link)))
            if target.is_relative_to(source_root):
                link.unlink()
                link.symlink_to(work / target.relative_to(source_root))


def baseline_git(run_dir: Path, work: Path, *args) -> bytes:
    """Git with its metadata outside the copy, so a helper cannot move the baseline."""
    fixed = ["--git-dir", run_dir / "baseline.git", "--work-tree", work]
    for setting in ("user.name=delegate", "user.email=delegate@localhost", "commit.gpgsign=false",
                    "core.hooksPath=/dev/null", "core.autocrlf=false", "core.quotepath=false"):
        fixed += ["-c", setting]
    return run_git(*fixed, *args, cwd=work)


def has_commit(top: Path) -> bool:
    try:
        run_git("rev-parse", "--verify", "--quiet", "HEAD", cwd=top)
    except RuntimeError:
        return False
    return True


def add_worktree(top: Path, run_id: str) -> None:
    """A detached worktree inside the project: no branch, no commit."""
    common = Path(os.fsdecode(run_git("rev-parse", "--path-format=absolute",
                                      "--git-common-dir", cwd=top).rstrip(b"\n")))
    exclude = common / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    lines = exclude.read_text() if exclude.exists() else ""
    if f"/{WORKTREES}/" not in lines.splitlines():
        joint = "" if not lines or lines.endswith("\n") else "\n"
        exclude.write_text(f"{lines}{joint}/{WORKTREES}/\n")
    run_git("worktree", "add", "--quiet", "--detach", top / WORKTREES / run_id, "HEAD", cwd=top)


def build_workspace(source: Path, run_dir: Path, run_id: str) -> Workspace:
    """Where the helper will work: the project's state, uncommitted changes included."""
    source = Path(source).resolve()
    if not source.is_dir():
        raise ValueError(f"source is not a folder: {source}")
    top = git_toplevel(source)
    source_root = top or source
    if (source_root == Path(source_root.anchor)
            or Path.home().resolve().is_relative_to(source_root)
            or home_dir().is_relative_to(source_root)):
        raise ValueError(f"{source_root} is too broad: choose a project folder, not your home "
                         "folder or one that holds it or the run folder")
    # Changes made in a delegation worktree would never reach the project, and its
    # `finish` would delete the new run's worktree with it.
    owner = next((r["id"] for r in load_records() if r["status"] != "removed"
                  and source.is_relative_to(Path(r["work"]))), None)
    if (owner or source.is_relative_to(home_dir())
            or WORKTREES in source.relative_to(source_root).parts):
        raise ValueError(f"{source} is inside a delegation worktree"
                         f"{f' (run {owner})' if owner else ''}: give the project folder")
    worktree = bool(top) and has_commit(top)
    work = top / WORKTREES / run_id if worktree else run_dir / "work"
    if worktree:
        add_worktree(top, run_id)
    try:
        if worktree:
            overlay(top, work)
        elif top:  # a repository without a commit cannot have a worktree
            run_git("clone", "--quiet", "--no-hardlinks", top, work, cwd=run_dir)
            overlay(top, work)
            run_git("remote", "remove", "origin", cwd=work)
        else:
            shutil.copytree(source, work, symlinks=True,
                            ignore=shutil.ignore_patterns(*SKIP_NAMES))
        work = work.resolve()
        retarget_symlinks(work, source_root)
        baseline_git(run_dir, work, "init", "--quiet")
        if not top:
            (run_dir / "baseline.git" / "info").mkdir(exist_ok=True)
            (run_dir / "baseline.git" / "info" / "exclude").write_text(
                "\n".join(SKIP_NAMES) + "\n")
        baseline_git(run_dir, work, "add", "-A", "-f")
        commit_baseline(run_dir, work)
        cwd = work / source.relative_to(source_root)
        cwd.mkdir(parents=True, exist_ok=True)
    except BaseException:
        if worktree:  # the caller removes the run folder; the worktree is in the project
            with contextlib.suppress(RuntimeError):
                run_git("worktree", "remove", "--force", work, cwd=top)
        raise
    return Workspace(work, cwd, source_root, worktree)


def commit_baseline(run_dir: Path, work: Path) -> None:
    """Record what is staged in the baseline; later patches start from here."""
    baseline_git(run_dir, work, "commit", "--quiet", "--allow-empty", "--no-verify",
                 "-m", "baseline")


def make_patch(run_dir: Path, ws: Workspace) -> tuple[bytes, list[str]]:
    """Everything the helper changed in the copy since the baseline."""
    baseline_git(run_dir, ws.root, "add", "-A")
    diff = ["diff", "--cached", "--no-renames", "--no-ext-diff", "--no-textconv"]
    changed = [os.fsdecode(p) for p in
               baseline_git(run_dir, ws.root, *diff, "--name-only", "-z", "HEAD").split(b"\0") if p]
    patch = baseline_git(run_dir, ws.root, *diff, "--binary",
                         "--src-prefix=a/", "--dst-prefix=b/", "HEAD")
    return patch, changed


def left_out(run_dir: Path, ws: Workspace) -> list[str]:
    """New files a patch cannot carry because they are ignored. Tool caches are not listed."""
    found = baseline_git(run_dir, ws.root, "ls-files", "-z", "--others", "--ignored",
                         "--exclude-standard", "--directory").split(b"\0")
    names = (os.fsdecode(p) for p in found if p)
    return sorted(n for n in names if not set(Path(n).parts) & set(CACHE_NAMES))


# ---------------------------------------------------------------- run records

PENDING_LIMIT = 15 * 60  # how long a prepared run counts as about to start


def runs_dir() -> Path:
    return home_dir() / "runs"


def save_record(run_dir: Path, record: dict) -> None:
    temp = run_dir / "result.json.tmp"
    temp.write_text(json.dumps(record, indent=2))
    temp.replace(run_dir / "result.json")


def load_records() -> list[dict]:
    records = []
    for path in sorted(runs_dir().glob("*/result.json")):
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if "turns" in record:  # records of the earlier headless mode are left alone
            records.append(record)
    return records


def process_start(pid: int) -> str | None:
    """Start time of a live process; tells a reused process ID apart."""
    done = subprocess.run(["ps", "-o", "stat=,lstart=", "-p", str(pid)], capture_output=True,
                          text=True, env={**os.environ, "LC_ALL": "C", "TZ": "UTC"})
    parts = done.stdout.split(None, 1)
    if len(parts) != 2 or parts[0].startswith("Z"):
        return None
    return parts[1].strip()


def find_record(run_id: str) -> tuple[Path, dict] | None:
    if not re.fullmatch(r"\w[\w.-]*", run_id):
        return None
    try:
        record = json.loads((runs_dir() / run_id / "result.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or "turns" not in record or record.get("id") != run_id:
        return None  # records of the earlier headless mode are left alone
    return runs_dir() / run_id, record


def tool_open(record: dict) -> bool:
    """Whether the helper's process in the terminal is still there."""
    started = process_start(record.get("tool_pid") or 0)
    return bool(started) and started == record.get("tool_started")


def active(record: dict) -> bool:
    if tool_open(record):
        return True
    return (record["status"] == "prepared"
            and time.time() - parse_iso(record["turns"][-1]["at"]) < PENDING_LIMIT)


def count_low_runs(tool: str, five_hour_reset: str | None) -> int:
    """Tasks sent in the low band inside the current 5-hour window."""
    try:
        window_start = parse_iso(five_hour_reset) - 5 * 3600
    except (TypeError, ValueError):
        window_start = time.time() - 5 * 3600
    return sum(1 for r in load_records() if r["tool"] == tool for turn in r["turns"]
               if turn["band"] == "low" and parse_iso(turn["at"]) >= window_start)


@contextlib.contextmanager
def launch_lock():
    home_dir().mkdir(parents=True, exist_ok=True)
    with open(home_dir() / "lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


# ---------------------------------------------------------------- session records

def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser()


def agy_home() -> Path:
    return Path(os.environ.get("AGY_HOME") or "~/.gemini/antigravity-cli").expanduser()


def session_files(tool: str, since: float) -> list[Path]:
    """The tool's session files written after `since`."""
    root, pattern = ((codex_home() / "sessions", "*/*/*/rollout-*.jsonl") if tool == "codex" else
                     (agy_home() / "brain", "*/.system_generated/logs/transcript.jsonl"))
    found = []
    for path in root.glob(pattern):
        try:
            if path.stat().st_mtime >= since - 5:
                found.append(path)
        except OSError:
            continue
    return found


TURN_EVENTS = ("task_started", "task_complete", "turn_aborted")  # Codex's turn records


class SessionLog:
    """A session file read as it grows, so that each complete line is parsed only once.

    Codex only appends to its files. An Antigravity transcript is read again whole when it
    changes: nothing says it is only appended to, and it stays small.
    """

    def __init__(self, path: Path, marker: str | None = None, whole: bool = False):
        self.path, self.marker, self.whole = path, marker, whole
        self.stamp = None
        self.reset()

    def reset(self) -> None:
        self.offset = 0
        self.first = None  # the first record, which says whose session it is
        self.seen = self.marker is None  # whether the task's marker has appeared
        self.event = None  # the last Codex turn record after the marker
        self.last = None  # the last record after the marker

    def update(self) -> "SessionLog":
        try:
            info = self.path.stat()
            stamp = (info.st_size, info.st_mtime_ns)
            if self.whole:
                if stamp == self.stamp:
                    return self
                self.reset()
            elif info.st_size < self.offset:
                self.reset()
            elif info.st_size == self.offset:
                return self
            self.stamp = stamp
            with open(self.path, "rb") as handle:
                handle.seek(self.offset)
                data = handle.read()
        except OSError:
            return self
        end = data.rfind(b"\n") + 1  # a line still being written is read next time
        self.offset += end
        for line in data[:end].decode(errors="replace").splitlines():
            self.take(line)
        return self

    def take(self, line: str) -> None:
        try:
            record = json.loads(line)
        except ValueError:
            return
        if not isinstance(record, dict):
            return
        if self.first is None:
            self.first = record
        if not self.seen:
            self.seen = self.marker in line
            return
        self.last = record
        payload = record.get("payload")
        if (record.get("type") == "event_msg" and isinstance(payload, dict)
                and payload.get("type") in TURN_EVENTS):
            self.event = payload


def parent_session(log: SessionLog) -> str | None:
    """For a Codex sub-agent's file, the session that started it."""
    try:
        return log.first["payload"]["source"]["subagent"]["thread_spawn"]["parent_thread_id"]
    except (KeyError, TypeError):
        return None


def session_id(tool: str, log: SessionLog) -> str | None:
    if tool == "agy":
        return log.path.parents[2].name
    payload = (log.first or {}).get("payload")
    return payload.get("id") if isinstance(payload, dict) else None


def find_session(tool: str, marker: str, since: float, logs: dict) -> SessionLog | None:
    """The session that was given this run's task; a sub-agent may repeat it."""
    for path in session_files(tool, since):
        if path not in logs:
            logs[path] = SessionLog(path, marker, whole=tool == "agy")
        log = logs[path].update()
        if tool == "codex" and parent_session(log):
            continue
        if log.seen:
            return log
    return None


def turn_state(tool: str, log: SessionLog, closed: bool = False) -> tuple[str, str | None]:
    """("running" | "finished" | "aborted", answer) for what followed this run's task."""
    if not log.seen:
        return "running", None
    if tool == "codex":
        event = log.event
        if not event or event["type"] == "task_started":
            return "running", None
        if event["type"] == "turn_aborted":
            return "aborted", None
        return "finished", event.get("last_agent_message")
    last = log.last
    if not last:
        return "running", None
    answered = (last.get("type") == "PLANNER_RESPONSE" and last.get("status") == "DONE"
                and last.get("content") and not last.get("tool_calls"))
    # The transcript has no end-of-turn record, so an answer must also stay the last word.
    settle = float(os.environ.get("DELEGATE_AGY_SETTLE") or AGY_SETTLE)
    if answered and (closed or time.time() - modified(log.path) >= settle):
        return "finished", last["content"]
    return "running", None


def subagents(session: str, since: float, logs: dict) -> list[SessionLog]:
    """Files of the sub-agents a Codex session started, nested ones included."""
    known, found = {session}, []
    for path in session_files("codex", since):
        if path not in logs:
            logs[path] = SessionLog(path)
    candidates = [log.update() for log in logs.values()]
    grew = True
    while grew:
        grew = False
        for log in candidates:
            if parent_session(log) in known and log not in found:
                found.append(log)
                known.add(session_id("codex", log))
                grew = True
    return found


def busy(log: SessionLog) -> bool:
    return bool(log.event) and log.event["type"] == "task_started"


def modified(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


# ---------------------------------------------------------------- commands

def cmd_quota(args) -> int:
    tools = [args.tool] if args.tool else QUOTA_TOOLS
    quotas = [read_quota(tool, args.model) for tool in tools]
    if args.json:
        print(json.dumps([q.report() for q in quotas], indent=2))
    else:
        print(overview(quotas, time.time()))
    return 0


def usage_error(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 2


def refuse(message: str) -> int:
    print(f"refused: {message}")
    return 4


def read_brief(path: str) -> str:
    try:
        brief = Path(path).read_text()
    except (OSError, UnicodeError) as error:
        raise ValueError(f"cannot read the brief: {error}")
    if not brief.strip():
        raise ValueError("the brief is empty")
    return brief


def quota_gate(tool: str, quota: Quota, approved: bool, own_id: str = "") -> bool:
    """Print why the task may not be sent and return False, or return True."""
    others = any(r["tool"] == tool and r["id"] != own_id and active(r) for r in load_records())
    refusal = gate(quota, count_low_runs(tool, quota.five_hour_reset), others, approved)
    if refusal:
        print(f"not started: {refusal}")
        print(describe(quota))
        print("Ask the user how to continue. Add --approved only after they say yes.")
    return not refusal


def new_turn(record: dict, run_dir: Path, brief: str, quota: Quota) -> None:
    """Queue a task: the next launch of this run sends it."""
    number = len(record["turns"]) + 1
    # The marker is how the watcher recognizes this task in the tool's session records.
    marker = (f"(delegation run {record['id']})" if number == 1 else
              f"(delegation run {record['id']}, turn {number})")
    (run_dir / "brief.md").write_text(f"{brief.rstrip()}\n\n{marker}\n")
    record["turns"].append({"at": iso(time.time()), "band": quota.band, "marker": marker})
    record.update(status="prepared", tool_pid=None, tool_started=None, final=None,
                  quota_after=None)


def print_next_steps(record: dict) -> None:
    script = shlex.quote(str(Path(__file__).resolve()))
    print(f"worktree: {record['work']}")
    print("Start it in a terminal tab the user can watch:")
    print(f"  python3 {script} launch {record['id']}")
    print("Then wait for it in the background:")
    print(f"  python3 {script} watch {record['id']}")


def cmd_prepare(args) -> int:
    try:
        brief = read_brief(args.brief)
    except ValueError as error:
        return usage_error(str(error))
    folder = Path(args.dir).resolve()
    if not folder.is_dir():
        return usage_error(f"not a folder: {folder}")
    quota = read_quota(args.tool, args.model)
    with launch_lock():
        if not quota_gate(args.tool, quota, args.approved):
            return 3
        run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{args.tool}-{secrets.token_hex(2)}"
        run_dir = runs_dir() / run_id
        run_dir.mkdir(parents=True)
        try:
            ws = build_workspace(folder, run_dir, run_id)
        except Exception as error:
            shutil.rmtree(run_dir, ignore_errors=True)
            return usage_error(f"could not prepare the run: {error}")
        record = {
            "id": run_id, "tool": args.tool, "mode": args.mode, "model": args.model,
            "folder": str(folder), "source_root": str(ws.source_root), "work": str(ws.root),
            "cwd": str(ws.cwd), "worktree": ws.worktree,
            "approved": args.approved, "turns": [], "session": None, "changed_files": [],
            "left_out": [], "patch": None, "applied": 0,
        }
        new_turn(record, run_dir, brief, quota)
        save_record(run_dir, record)
    print(f"run {run_id}")
    print_next_steps(record)
    return 0


def temp_roots() -> list[Path]:
    return sorted({Path(p).resolve() for p in ("/tmp", os.environ.get("TMPDIR") or tempfile.gettempdir())})


def tool_command(record: dict, prompt: str) -> list[str]:
    binary = find_binary(record["tool"])
    read_only = record["mode"] == "read"
    subfolder = record["cwd"] != record["work"]
    resume = record["session"]
    model = record["model"]
    if record["tool"] == "agy":
        # Started in the worktree alone, Antigravity has run with no workspace at all and
        # searched other folders for the files, so the worktree is named twice.
        argv = [binary, "--mode", "plan" if read_only else "accept-edits",
                "--add-dir", record["work"]]
        argv += ["--model", model] if model else []
        argv += ["--conversation", resume] if resume else []
        prompt = (f"Work in {record['cwd']}: the files named here are in it. Change nothing "
                  f"outside {record['work']}.\n\n{prompt}")
        return argv + ["-i", prompt]
    argv = [binary, *(["resume"] if resume else []), "-C", record["cwd"],
            "-s", "read-only" if read_only else "workspace-write",
            "-a", "never" if read_only else "on-request",
            # Folders the user's config makes writable could include the project.
            "-c", "sandbox_workspace_write.writable_roots=[]"]
    argv += ["--add-dir", record["work"]] if subfolder and not read_only else []
    if any(Path(record["source_root"]).is_relative_to(root) for root in temp_roots()):
        # Codex may write temp folders by default, which would include this project.
        argv += ["-c", "sandbox_workspace_write.exclude_slash_tmp=true",
                 "-c", "sandbox_workspace_write.exclude_tmpdir_env_var=true"]
    argv += ["-m", model] if model else []
    return argv + ([resume] if resume else []) + ["--", prompt]


def cmd_launch(args) -> int:
    found = find_record(args.id)
    if not found:
        return usage_error(f"no run called {args.id}")
    try:
        with launch_lock():  # two terminals given the same line start one tool
            run_dir, record = find_record(args.id)
            if record["status"] != "prepared" or record["tool_pid"]:
                return refuse("this run has already been launched; use `followup` for "
                              "another task")
            argv = tool_command(record, (run_dir / "brief.md").read_text())
            record.update(status="running", tool_pid=os.getpid(),
                          tool_started=process_start(os.getpid()))
            save_record(run_dir, record)
        print(f"delegation {record['id']}: {record['tool']} in {record['cwd']}", flush=True)
        os.chdir(record["cwd"])
        os.execvp(argv[0], argv)  # the tool takes over this process and the terminal
    except OSError as error:
        record.update(status="failed", tool_pid=None, tool_started=None)
        save_record(run_dir, record)
        print(f"error: could not start {record['tool']}: {error}", file=sys.stderr)
        return 1


def workspace_of(record: dict) -> Workspace:
    return Workspace(Path(record["work"]), Path(record["cwd"]), Path(record["source_root"]),
                     record["worktree"])


def refresh_changes(run_dir: Path, record: dict) -> None:
    ws = workspace_of(record)
    patch, changed = make_patch(run_dir, ws)
    if changed:
        (run_dir / "changes.patch").write_bytes(patch)
    record.update(changed_files=changed, left_out=left_out(run_dir, ws),
                  patch=str(run_dir / "changes.patch") if changed else None)


def print_changes(record: dict) -> None:
    print(f"changed files: {', '.join(record['changed_files']) or 'none'}")
    if record["left_out"]:
        print(f"new ignored files, not in the patch: {', '.join(record['left_out'])}")
    if record["mode"] == "read" and record["changed_files"]:
        print("WARNING: a read-only run changed files")
    if record["patch"]:
        print(f"patch: {record['patch']}")


def cmd_watch(args) -> int:
    """Wait until the task finishes or goes quiet. Only reports: it never stops the tool."""
    found = find_record(args.id)
    if not found:
        return usage_error(f"no run called {args.id}")
    run_dir, record = found
    if record["status"] == "removed":
        return refuse("this run's worktree has been removed")
    tool, turn = record["tool"], record["turns"][-1]
    since = parse_iso(turn["at"])
    start = time.time()
    session, status, answer, waiting_on = None, None, None, tool
    found_logs, helper_logs = {}, {}
    poll = float(os.environ.get("DELEGATE_POLL") or POLL_SECONDS)
    while status is None:
        record = find_record(args.id)[1]
        launched, alive = record["tool_pid"] is not None, tool_open(record)
        session = session or find_session(tool, turn["marker"], since, found_logs)
        if session:
            state, answer = turn_state(tool, session.update(), closed=not alive)
            if state != "running":
                status = state
            elif not alive:
                status = "closed"
            else:
                helpers = (subagents(session_id(tool, session), since, helper_logs)
                           if tool == "codex" else [])
                # While a sub-agent works, only the sub-agents show whether the run is
                # alive: the main agent keeps writing as it waits for them.
                working = [p for p in helpers if busy(p)]
                last = max(modified(log.path) for log in working or [session, *helpers])
                if time.time() - max(last, start) > args.quiet_minutes * 60:
                    status = "quiet"
                    waiting_on = "a sub-agent" if working else tool
        elif launched and not alive:
            status = "closed"
        elif time.time() - start > args.startup_minutes * 60:
            status = "not_started"
        if status is None:
            time.sleep(poll)

    record = find_record(args.id)[1]
    record["status"] = status
    if session:
        record["session"] = session_id(tool, session)
    if status == "finished" and answer:
        final = run_dir / f"final-{len(record['turns'])}.md"
        final.write_text(answer)
        record["final"] = str(final)
    refresh_changes(run_dir, record)
    quota = read_quota(tool, record["model"])
    record["quota_after"] = quota.report()
    save_record(run_dir, record)

    print(f"status: {status}")
    if status == "quiet":
        print(f"nothing new for {args.quiet_minutes:g} min while waiting on {waiting_on}. It may "
              "be waiting for your approval in the terminal, or stuck. It was left running.")
    elif status == "closed":
        print("the tool was closed before the task finished")
    elif status == "not_started":
        print("no session appeared: was it launched, or is it waiting at a prompt in the terminal?")
    if record["final"]:
        print(f"answer: {record['final']}")
    if record["session"]:
        print(f"session: {record['session']}")
    print_changes(record)
    if status == "finished" and record["mode"] == "edit" and not record["changed_files"]:
        print("NOTE: the task finished but changed no files. Read the answer: the helper "
              "may say it was blocked or could not find the files.")
    print(describe(quota))
    return 0 if status == "finished" else 1


def open_run(run_id: str) -> tuple[Path, dict] | int:
    """A run whose worktree still exists, or the exit code to return."""
    found = find_record(run_id)
    if not found:
        return usage_error(f"no run called {run_id}")
    if found[1]["status"] == "removed":
        return refuse("this run's worktree has been removed")
    return found


def cmd_changes(args) -> int:
    found = open_run(args.id)
    if isinstance(found, int):
        return found
    run_dir, record = found
    refresh_changes(run_dir, record)
    save_record(run_dir, record)
    print_changes(record)
    return 0


def cmd_apply(args) -> int:
    found = open_run(args.id)
    if isinstance(found, int):
        return found
    run_dir, record = found
    if record["mode"] == "read":
        return refuse("a read-only run is never applied")
    if record["status"] != "finished" and tool_open(record):
        return refuse("a task may still be running in the terminal")
    shown = record["changed_files"] and record["patch"] and Path(record["patch"]).read_bytes()
    refresh_changes(run_dir, record)
    save_record(run_dir, record)
    if not record["changed_files"]:
        print("nothing to apply: no changes since the last apply")
        return 0
    if Path(record["patch"]).read_bytes() != shown:
        print_changes(record)
        return refuse("the worktree changed after its changes were last shown. Read the "
                      "new patch, then run apply again")
    target = Path(record["source_root"])
    # Without a ceiling, Git could adopt a parent repository and skip files silently.
    os.environ["GIT_CEILING_DIRECTORIES"] = str(target.parent)
    try:
        run_git("apply", "--check", "--whitespace=nowarn", record["patch"], cwd=target)
        run_git("apply", "--whitespace=nowarn", record["patch"], cwd=target)
    except (RuntimeError, OSError) as error:
        return refuse(f"the changes do not apply cleanly to {target}: {error}")
    record["applied"] += 1
    applied = run_dir / f"applied-{record['applied']}.patch"
    shutil.copy(record["patch"], applied)
    print(f"applied to {target}: {', '.join(record['changed_files'])}")
    print("nothing was staged or committed")
    # What was staged for the patch is what was applied; a later write stays for review.
    commit_baseline(run_dir, Path(record["work"]))
    record.update(changed_files=[], patch=str(applied))
    save_record(run_dir, record)
    return 0


def cmd_followup(args) -> int:
    found = open_run(args.id)
    if isinstance(found, int):
        return found
    run_dir, record = found
    if tool_open(record):
        return refuse("the tool is still open: type the follow-up in that terminal, or close it")
    if not record["session"]:
        return refuse("there is no session to resume; watch the run first, or prepare a new one")
    try:
        brief = read_brief(args.brief)
    except ValueError as error:
        return usage_error(str(error))
    quota = read_quota(record["tool"], record["model"])
    with launch_lock():
        if not quota_gate(record["tool"], quota, args.approved, record["id"]):
            return 3
        new_turn(record, run_dir, brief, quota)
        save_record(run_dir, record)
    print(f"run {record['id']}")
    print_next_steps(record)
    return 0


def cmd_finish(args) -> int:
    """Remove the run's worktree. Its record, patches and answers stay."""
    found = open_run(args.id)
    if isinstance(found, int):
        return found
    run_dir, record = found
    if tool_open(record):
        return refuse("the tool is still open in the terminal: close it first")
    work = Path(record["work"])
    source_root = Path(record["source_root"])
    own = (source_root / WORKTREES / record["id"] if record["worktree"] else run_dir / "work")
    if work.resolve() != own.resolve():
        return refuse(f"{work} is not the folder this run made ({own}); nothing was removed")
    if work.is_dir() and record["worktree"]:
        listed = run_git("worktree", "list", "--porcelain", "-z", cwd=source_root).split(b"\0")
        inner = [os.fsdecode(entry[len(b"worktree "):]) for entry in listed
                 if entry.startswith(b"worktree ")]
        inner = [p for p in inner if Path(p).resolve().is_relative_to(work.resolve())
                 and Path(p).resolve() != work.resolve()]
        if inner:
            return refuse(f"other worktrees are inside this one: {', '.join(inner)}. "
                          "Nothing was removed")
    if work.is_dir():
        refresh_changes(run_dir, record)
        lost = record["changed_files"] + record["left_out"]
        if lost and not args.discard:
            save_record(run_dir, record)
            return refuse(f"not applied and would be lost: {', '.join(lost)}. Apply them or copy "
                          "them out; use --discard only if the user agrees")
        if record["worktree"]:
            run_git("worktree", "remove", "--force", work, cwd=Path(record["source_root"]))
        else:
            shutil.rmtree(work)
    record["status"] = "removed"
    save_record(run_dir, record)
    print(f"removed {work}")
    return 0


def cmd_status(args) -> int:
    rows = [{"id": r["id"], "tool": r["tool"], "mode": r["mode"], "status": r["status"],
             "tool_open": tool_open(r), "work": r["work"]}
            for r in load_records()]
    if args.json:
        print(json.dumps(rows, indent=2))
    elif not rows:
        print("no runs")
    else:
        for row in rows:
            terminal = "open" if row["tool_open"] else "closed"
            print(f"{row['id']}  {row['mode']:<4}  {row['status']:<11} terminal {terminal}  "
                  f"{row['work']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="delegate.py", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name, handler, help_text, run_id=False):
        added = commands.add_parser(name, help=help_text)
        if run_id:
            added.add_argument("id")
        added.set_defaults(handler=handler)
        return added

    quota = command("quota", cmd_quota, "show quota left, reset times and bands")
    quota.add_argument("tool", nargs="?", choices=QUOTA_TOOLS)
    quota.add_argument("--model", help="agy model, to pick its quota group")
    quota.add_argument("--json", action="store_true")

    prepare = command("prepare", cmd_prepare, "check quota and make a worktree for a task")
    prepare.add_argument("tool", choices=TOOLS)
    prepare.add_argument("--mode", required=True, choices=("read", "edit"))
    prepare.add_argument("--dir", required=True, help="the project folder")
    prepare.add_argument("--brief", required=True, help="file holding the task")
    prepare.add_argument("--model", help="default: the tool's own setting")
    prepare.add_argument("--approved", action="store_true",
                         help="the user agreed to run despite low or unknown quota")

    command("launch", cmd_launch, "start the tool here, in this terminal", run_id=True)
    watch = command("watch", cmd_watch, "wait until the task finishes or goes quiet",
                    run_id=True)
    watch.add_argument("--quiet-minutes", type=float, default=QUIET_MINUTES)
    watch.add_argument("--startup-minutes", type=float, default=STARTUP_MINUTES)
    command("changes", cmd_changes, "show what the run changed in its worktree", run_id=True)
    command("apply", cmd_apply, "bring reviewed changes into the project", run_id=True)
    followup = command("followup", cmd_followup, "send another task to the same session",
                       run_id=True)
    followup.add_argument("--brief", required=True)
    followup.add_argument("--approved", action="store_true")
    finish = command("finish", cmd_finish, "remove the run's worktree", run_id=True)
    finish.add_argument("--discard", action="store_true",
                        help="the user agreed to lose what was not applied")
    status = command("status", cmd_status, "list runs and their worktrees")
    status.add_argument("--json", action="store_true")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
