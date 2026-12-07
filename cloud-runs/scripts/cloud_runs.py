#!/usr/bin/env python3
"""cloud-runs: run a project's training script on Kaggle or Colab from the terminal.

Usage: uv run --no-project --python '>=3.11' <skill>/scripts/cloud_runs.py <verb> [options]
Verbs: init doctor quota remote canary plan submit status logs watch collect cancel delete. Exit codes: 0 ok, 2 usage/config,
3 refused (gate/approval), 4 remote failure, 5 verification failure.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import platform as _platform
import shutil
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402
from common import (EXIT_OK, EXIT_REMOTE, CloudRunsError, ConfigError, RefusedError, RemoteError,  # noqa: E402
                    load_config, next_attempt, plan_digest, read_receipt, run_dir, scrub, stage_bundle)

SCRIPTS_DIR = Path(__file__).resolve().parent
QUEUE_HINT_AFTER_S = 300  # a Kaggle run still queued after this long gets a one-time hint
REPLAY_GRACE_S = 60.0  # Kaggle: the one final replay of lines the live stream missed
FINAL_LOG_GRACE_S = 30.0  # Kaggle: how long the live log stream may take to end by itself once the run is over
LIVE_TICK_S = 50.0  # Colab: one live-log tick. Each tick starts a new `colab exec` (about 5-13 s seen for real), so short ticks leave long gaps
_sleep = time.sleep
_monotonic = time.monotonic

SKELETON = """\
# compute.toml: tells cloud-runs what to ship and how to run it. Paths are relative to this folder.
[run]
entrypoint = "train.py"          # your training script (must be inside [code].include)
args       = []                  # e.g. ["--config", "configs/lora.yaml", "--seed", "42"]; `plan ... -- <args>` overrides
outputs    = ["out/**"]
# requirements = "requirements-remote.txt"   # pinned pip requirements, installed on the remote machine

[code]                           # small; re-uploaded every run
include = ["*.py"]
exclude = ["**/__pycache__"]

[data]                           # large; re-uploaded only when its content hash changes
include = []                     # e.g. ["data/views/*.parquet"]

[kaggle]
accelerator = "NvidiaTeslaT4"    # exact Kaggle machine shape; "none" = CPU
internet = true
timeout_h = 5
dataset_prefix = "myproject"     # -> <you>/myproject-code, <you>/myproject-data, kernel <you>/myproject-runner

[colab]
accelerator = "T4"               # must be eligible for your Colab plan
checkpoint_poll_min = 10
"""


# ---------------------------------------------------------------- helpers

def _out(msg: str = "") -> None:
    print(scrub(msg), flush=True)


def _backend(platform: str, cfg):
    if platform == "kaggle":
        import kaggle_backend
        return kaggle_backend.KaggleBackend(cfg)
    if platform == "colab":
        return _make_colab(cfg)
    raise ConfigError(f"unknown platform {platform!r}")


def _make_colab(cfg):
    import colab_backend
    return colab_backend.ColabBackend(cfg)


@contextlib.contextmanager
def _stage(cfg, platform: str):
    """Build the code and data bundles into a folder of their own and remove it afterwards: a `plan` running at the same
    time as a `submit` can never replace the archive the submit is uploading."""
    import tempfile
    parent = Path(cfg.project) / ".cloud-runs" / "stage" / platform
    parent.mkdir(parents=True, exist_ok=True)
    base = Path(tempfile.mkdtemp(prefix="build-", dir=parent))
    try:
        code = stage_bundle(cfg.project, "code", cfg.code, base / "code", extra={common.RUNNER_MEMBER: SCRIPTS_DIR / "remote_runner.py"})
        data = stage_bundle(cfg.project, "data", cfg.data, base / "data")
        yield code, data
    finally:
        shutil.rmtree(base, ignore_errors=True)


def _format_quota(quota) -> str:
    """One readable line. Kaggle returns a list of {resource, remaining, total, refreshAt}."""
    if not quota:
        return "unknown"
    if isinstance(quota, dict) and isinstance(quota.get("usage"), str):  # Colab: `colab usage` prints several lines
        return "; ".join(line.strip() for line in quota["usage"].splitlines() if line.strip())
    rows = quota.get("raw") if isinstance(quota, dict) else None
    if isinstance(rows, list) and rows and all(isinstance(r, dict) and "resource" in r for r in rows):
        return "; ".join(f"{r['resource']} {r.get('remaining', '?')} left of {r.get('total', '?')}"
                         + (f" (resets {str(r['refreshAt'])[:10]})" if r.get("refreshAt") else "") for r in rows)
    return json.dumps(quota, sort_keys=True)


def _list_files(files, limit: int) -> None:
    """Show the owner exactly what would be uploaded. Hidden files (dot-names) are flagged."""
    for f in files[:limit]:
        if f.rel == common.RUNNER_MEMBER:
            note = "  (cloud-runs runner, shipped with your code)"
        else:
            note = "  (hidden file)" if any(part.startswith(".") for part in f.rel.split("/")) else ""
        _out(f"  {f.rel}  ({f.size} bytes){note}")
    if len(files) > limit:
        _out(f"  ... and {len(files) - limit} more")


def _plans_dir(project: Path) -> Path:
    return Path(project) / ".cloud-runs" / "plans"


def _build(cfg, platform: str, name: str, attempt: int, args, backend, code, data):
    remote = backend.remote_data_digest() if (data.files and hasattr(backend, "remote_data_digest")) else None
    quota = backend.quota() if hasattr(backend, "quota") else None
    plan = common.build_plan(cfg, platform, name, attempt, tuple(args), code, data, remote, quota)
    return plan, code, data


def _receipt_backend(ns):
    project = _project(ns)
    cfg = load_config(project)
    rec = read_receipt(project, ns.run_id)
    return project, cfg, _backend(rec.get("platform", "kaggle"), cfg), rec


def _project(ns) -> Path:
    return Path(ns.project or os.getcwd()).resolve()


# ---------------------------------------------------------------- verbs

def cmd_init(ns) -> int:
    project = _project(ns)
    target = project / "compute.toml"
    if target.exists():
        raise RefusedError(f"{target} already exists; edit it instead of overwriting")
    target.write_text(SKELETON)
    _out(f"wrote {target}")
    _out("tip: add `.cloud-runs/` to your .gitignore (receipts and staging live there).")
    return EXIT_OK


def cmd_doctor(ns) -> int:
    cfg = load_config(_project(ns))
    wanted = [p for p in ("kaggle", "colab") if ns.platform in (p, "both") and getattr(cfg, p) is not None]
    if not wanted:
        raise ConfigError("no matching platform section in compute.toml")
    failed = False
    for platform in wanted:
        _out(f"[{platform}]")
        for name, ok, detail in _backend(platform, cfg).doctor():
            _out(f"  {'ok  ' if ok else 'FAIL'} {name}: {detail}")
            failed = failed or not ok
    return EXIT_REMOTE if failed else EXIT_OK


def cmd_plan(ns) -> int:
    project = _project(ns)
    cfg = load_config(project)
    backend = _backend(ns.platform, cfg)
    attempt = next_attempt(project, ns.name)
    args = [a for a in ns.train_args if a != "--"] if ns.train_args else list(cfg.run.args)
    if ns.train_args and ns.train_args[0] == "--":
        args = ns.train_args[1:]
    why = common.secret_in_args(args)
    if why:  # never written to disk, printed or sent anywhere
        raise RefusedError(f"the training arguments look like they contain a credential ({why}); pass secrets another way "
                           "(cloud-runs never sends secrets to a remote run)")
    with _stage(cfg, ns.platform) as (code, data):
        plan, code, data = _build(cfg, ns.platform, ns.name, attempt, args, backend, code, data)
    digest = plan_digest(plan)
    d = _plans_dir(project)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{digest[:12]}.json").write_text(json.dumps({**plan, "digest": digest}, indent=1, ensure_ascii=False))
    _out(f"platform:    {plan['platform']}")
    _out(f"run id:      {plan['run_id']}")
    _out(f"entrypoint:  {plan['entrypoint']} {' '.join(plan['args'])}")
    _out(f"accelerator: {plan['accelerator']}" + (f"  (timeout {plan['timeout_h']} h)" if plan["timeout_h"] else ""))
    where = "datasets and notebook are always private" if plan["platform"] == "kaggle" else "files go only to your own Colab VM; nothing is published"
    _out(f"visibility:  {plan['visibility']} ({where})")
    if plan["dataset_slugs"]:
        _out(f"datasets:    {plan['dataset_slugs']['code']}, {plan['dataset_slugs']['data']}")
    _out(f"code:        {len(code.files)} files, {code.total_bytes} bytes, digest {code.digest[:12]}")
    _list_files(code.files, limit=60)
    _out(f"data:        {len(data.files)} files, {data.total_bytes} bytes, digest {data.digest[:12]}, upload: {plan['data_upload']}")
    _list_files(data.files, limit=25)
    _out("quota:       " + _format_quota(plan["quota"]))
    _out(f"PLAN-DIGEST: {digest}")
    if plan["data_upload"] == "required":
        _out(f"DATA-DIGEST: {plan['data_digest']}")
        _out("The data dataset must be uploaded or updated: approve it separately with --approve-data.")
    _out("Show this plan to the owner. Nothing has been uploaded or submitted.")
    return EXIT_OK


def cmd_submit(ns) -> int:
    project = _project(ns)
    if not ns.approve:
        raise RefusedError("no approval given: run `plan`, show it to the owner, then `submit --approve <PLAN-DIGEST>`")
    saved_file = _plans_dir(project) / f"{ns.approve[:12]}.json"
    if not saved_file.is_file():
        raise RefusedError("unknown plan digest: run `plan` first and use its PLAN-DIGEST")
    saved = json.loads(saved_file.read_text())
    if ns.platform and ns.platform != saved["platform"]:
        raise ConfigError(f"--platform {ns.platform} does not match the approved plan ({saved['platform']})")
    cfg = load_config(project)
    backend = _backend(saved["platform"], cfg)
    with _stage(cfg, saved["platform"]) as (code, data):  # exactly these bytes are checked against the approval and uploaded
        plan, code, data = _build(cfg, saved["platform"], saved["name"], saved["attempt"], saved["args"], backend, code, data)
        rec = backend.submit(plan, code, data, ns.approve, ns.approve_data)
    _out(f"submitted {rec['run_id']} (status {rec['status']})")
    ref = rec.get("kernel_ref") or {}
    if ref.get("url"):
        _out(f"url: {ref['url']}")
    _out(f"next: cloud_runs.py watch {rec['run_id']}   then   collect {rec['run_id']}")
    return EXIT_OK


def _platforms(cfg, which: str) -> list[str]:
    wanted = [p for p in ("kaggle", "colab") if which in (p, "both") and getattr(cfg, p) is not None]
    if not wanted:
        raise ConfigError("no matching platform section in compute.toml")
    return wanted


def cmd_quota(ns) -> int:
    cfg = load_config(_project(ns))
    unreadable = False
    for platform in _platforms(cfg, ns.platform):
        q = _backend(platform, cfg).quota()
        if q is None:
            _out(f"{platform}: quota unknown (could not read it; try `doctor`)")
            unreadable = True
        elif platform == "colab":
            _out(f"colab: {q.get('usage')}")
        else:
            _out(f"kaggle: {_format_quota(q)}")
    return EXIT_REMOTE if unreadable else EXIT_OK


def cmd_remote(ns) -> int:
    """What this project has on the platforms and in local receipts. Read-only."""
    project = _project(ns)
    cfg = load_config(project)
    for platform in _platforms(cfg, ns.platform):
        backend = _backend(platform, cfg)
        inv = backend.remote_inventory()
        _out(f"[{platform}]")
        if platform == "kaggle":
            _out(f"  owner: {inv['owner']}")
            for kind, d in inv["datasets"].items():
                if d["exists"]:
                    _out(f"  dataset {d['ref']}: version {d['version']}, {d['status']}, content {d['digest12'] or 'unknown'}")
                else:
                    _out(f"  dataset {d['ref']}: not found")
            _out(f"  notebook {inv['notebook']['ref']}: {inv['notebook']['state']}")
        else:
            if not inv["sessions"]:
                _out("  no Colab sessions recorded in receipts")
            for sess in inv["sessions"]:
                if sess["alive"]:
                    _out(f"  {sess['session']} ({sess['run_id']}, {sess['receipt_status']}): STILL RUNNING, spending compute units; "
                         f"stop it with `cancel {sess['run_id']} --yes`")
                else:
                    _out(f"  {sess['session']} ({sess['run_id']}, {sess['receipt_status']}): stopped")
            for other in inv.get("foreign", []):
                _out(f"  {other['endpoint']} [{other['name']}] {other['hardware']}: active, NOT started by this project "
                     "(for example a browser notebook). It is never stopped by cloud-runs; disconnect it in Colab if you do not need it.")
            if not inv["sessions"] and not inv.get("foreign"):
                _out("  no active Colab sessions")
    if cfg.kaggle is not None and ns.platform in ("kaggle", "both"):
        kb = _backend("kaggle", cfg)
        for r in common.list_receipts(project):  # a run that looks unfinished may have ended: ask Kaggle (read only), update the local receipt
            if r.get("platform") == "kaggle" and r.get("status") in ("submitted", "staged") and (r.get("kernel_ref") or {}).get("version"):
                try:
                    kb.status(r["run_id"])
                except CloudRunsError:
                    pass
    runs = common.list_receipts(project)
    _out(f"[local runs] {len(runs)} receipt(s) in {project / '.cloud-runs' / 'runs'}")
    for r in runs[:15]:
        _out(f"  {r.get('run_id')}  {r.get('status'):<14} {r.get('platform')}  {r.get('hardware_id') or r.get('hardware_requested')}"
             + (f"  {r['gpu_hours']} h" if r.get("gpu_hours") is not None else ""))
    return EXIT_OK


def cmd_canary(ns) -> int:
    import canary_project
    target = Path(ns.dir).expanduser().resolve()
    files = canary_project.write_canary(target, username=ns.username, big_mib=ns.big_mib)
    _out(f"wrote the canary project to {target}: {', '.join(files)}")
    _out(f"next: cd {target} && cr doctor && cr plan --platform kaggle --name CANARY1   (CPU first: free; see references/canary.md)")
    return EXIT_OK


def cmd_status(ns) -> int:
    project, _, backend, _ = _receipt_backend(ns)
    _out(f"{ns.run_id}: {backend.status(ns.run_id)}")
    why = read_receipt(project, ns.run_id).get("failure_message")
    if why:
        _out(f"  Kaggle says: {why}")
    return EXIT_OK


def cmd_logs(ns) -> int:
    _, _, backend, _ = _receipt_backend(ns)
    wait = getattr(backend, "wait_until_started", None)  # Kaggle: a queued run has no log stream yet
    if ns.follow and wait:
        wait(ns.run_id, _sleep)
    backend.logs(ns.run_id, follow=ns.follow)
    return EXIT_OK


def cmd_watch(ns) -> int:
    project, cfg, backend, _ = _receipt_backend(ns)
    if ns.keepalive and os.path.realpath(sys.argv[0]) == os.path.realpath(__file__):
        sysname, tmux = _platform.system(), common.in_tmux()
        common.maybe_reexec_with_keepalive(sys.argv, sysname, tmux, lambda n: shutil.which(n) is not None, os.execvp, os.environ)
        warn = common.keepalive_warning(sysname, tmux, lambda n: shutil.which(n) is not None)
        if warn:
            print(f"cloud-runs: warning: {warn}", file=sys.stderr)
    live = getattr(backend, "follow", None) if ns.logs else None              # Colab: short ticks that stream the log
    follow_logs = getattr(backend, "follow_logs", None) if ns.logs else None  # Kaggle: a log stream next to the polling
    window = min(ns.interval or LIVE_TICK_S, 60.0)
    if live:
        interval = 1.0
    else:
        interval = ns.interval if ns.interval is not None else (15.0 if follow_logs else getattr(backend, "poll_interval_s", 60.0))
    on_poll = getattr(backend, "on_poll", None)  # Colab: pull the newest checkpoint after a poll
    start = _monotonic()
    queue_hint_shown, follower, shown, last_state = False, None, 0, None
    try:
        while True:
            state = live(ns.run_id, window=window) if live else backend.status(ns.run_id)
            if state != last_state or not ns.logs:  # with live logs only state changes are announced
                _out(f"{time.strftime('%H:%M:%S')} {ns.run_id}: {state}")
                last_state = state
            finished = state in ("complete", "error", "cancelled", "lost")
            if follow_logs:
                if follower and not follower.running():
                    shown = max(shown, follower.drained_count())
                if finished:
                    ended = False
                    if follower and follower.running():
                        ended = follower.stop(grace=FINAL_LOG_GRACE_S)  # the stream ends by itself once the run is over
                        shown = max(shown, follower.drained_count())
                    if not ended:  # never started (short run), dropped or cut off: one bounded replay of what was not shown
                        follower = follow_logs(ns.run_id, skip=shown, live=False)
                        if not follower.stop(grace=REPLAY_GRACE_S):
                            _out(f"note: the log stream did not finish within {int(REPLAY_GRACE_S)} s, so the log above may be incomplete. "
                                 f"`logs {ns.run_id}` shows the whole saved log.")
                elif state == "running" and (follower is None or not follower.running()):
                    follower = follow_logs(ns.run_id, skip=shown)
            if state == "complete":
                _out(f"done. next: cloud_runs.py collect {ns.run_id}")
                return EXIT_OK
            rec = read_receipt(project, ns.run_id)
            vm = ""
            if rec.get("session"):
                vm = (f" The Colab VM '{rec['session']}' may still be running and spending compute units: "
                      f"`cancel {ns.run_id} --yes` stops it.")
            if state == "not-started":
                raise RemoteError(f"run {ns.run_id} never started on the VM: `submit` failed before launching it (if `submit` is still "
                                  "running elsewhere, let it finish). Run the same `submit` command again." + vm)
            if state == "lost":
                last = (rec.get("last_checkpoint") or {}).get("local")
                raise RemoteError(f"the Colab VM for {ns.run_id} was lost (reclaimed or stopped, or this machine was offline for several polls). "
                                  + (f"Last checkpoint pulled to this machine: {last}. " if last else "No checkpoint had been pulled. ")
                                  + "Plan and submit a new attempt that resumes from it. Colab reports the VM gone, so nothing is spending units.")
            if state == "cancelled" and not rec.get("session") and rec.get("failure_message"):
                why = rec["failure_message"]
                hint = ("It ran until Kaggle stopped it: if it needs longer, raise [kaggle].timeout_h in compute.toml, then `plan` a new attempt. "
                        if "execution duration" in why else "")
                raise RemoteError(f"run {ns.run_id} was stopped by Kaggle: \"{why}\". {hint}See `logs {ns.run_id}`; "
                                  f"`collect {ns.run_id}` downloads whatever it wrote.")
            if state == "cancelled" and not rec.get("session"):
                raise RemoteError(f"run {ns.run_id} was cancelled on Kaggle. A run cancelled while still queued never started (no quota is used); "
                                  "this usually means no accelerator became free in time, or it was stopped in the browser. "
                                  "`plan` again to retry: datasets that did not change are not uploaded again.")
            if state in ("error", "cancelled"):  # a cancelled Colab run's VM was stopped by `cancel`
                raise RemoteError(f"run {ns.run_id} ended with state {state}; see `logs {ns.run_id}`." + (vm if state == "error" else ""))
            if state == "running" and on_poll:
                on_poll(ns.run_id)
            elapsed = _monotonic() - start
            if state == "queued" and not queue_hint_shown and elapsed > QUEUE_HINT_AFTER_S and not rec.get("session"):
                queue_hint_shown = True
                _out(f"note: still queued after {int(elapsed // 60)} min. Kaggle limits concurrent GPU sessions and queues when no accelerator is free. "
                     "Check Your Work > Active Events on kaggle.com for a running session (an open notebook editor with a started session "
                     "counts) and stop it. If Active Events lists only this run, nothing of yours is blocking it: it is Kaggle's own queue (seen for over 4 hours on T4 "
                     "with no reason shown). Waiting costs no quota; `cancel` instructions: `cancel " + ns.run_id + " --yes`.")
            if elapsed > ns.max_hours * 3600:
                raise RemoteError(f"gave up watching {ns.run_id} after {ns.max_hours} h (last state: {state})")
            _sleep(interval)
    finally:
        if follower and follower.running():
            follower.stop(grace=0)


def cmd_collect(ns) -> int:
    project, _, backend, _ = _receipt_backend(ns)
    dest = Path(ns.dest) if ns.dest else run_dir(project, ns.run_id) / "outputs"
    rec = backend.collect(ns.run_id, dest)
    _out(f"collected {len(rec['outputs'])} files into {dest}; run_summary.json present")
    _out(common.format_hardware(rec.get("hardware")))
    warning = common.hardware_warning(rec)
    if warning:
        _out(warning)
    return EXIT_OK


def _need_yes(ns, verb: str) -> None:
    if not ns.yes:
        raise RefusedError(f"{verb} needs --yes. Ask the owner first, then pass --yes.")


def cmd_cancel(ns) -> int:
    _need_yes(ns, "cancel")
    _, _, backend, rec = _receipt_backend(ns)
    backend.cancel(ns.run_id)
    _out(f"cancelled {ns.run_id}" + (f"; VM {rec['session']} stopped" if rec.get("session") else ""))
    return EXIT_OK


def cmd_delete(ns) -> int:
    _need_yes(ns, "delete")
    _, _, backend, _ = _receipt_backend(ns)
    backend.delete(ns.run_id)
    _out(f"deleted remote objects for {ns.run_id} (the run's local receipt is kept)")
    return EXIT_OK


# ---------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="cloud_runs.py", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="verb", required=True)

    def add(name, func, help_):
        p = sub.add_parser(name, help=help_)
        p.add_argument("--project", help="project folder (default: current directory)")
        p.set_defaults(func=func)
        return p

    add("init", cmd_init, "write a compute.toml skeleton")
    p = add("doctor", cmd_doctor, "check tools, sign-in and quota")
    p.add_argument("--platform", choices=["kaggle", "colab", "both"], default="both")
    p = add("quota", cmd_quota, "show GPU/TPU hours left (Kaggle) or compute units (Colab)")
    p.add_argument("--platform", choices=["kaggle", "colab", "both"], default="both")
    p = add("remote", cmd_remote, "list what this project has on the platforms, running Colab VMs, and local runs (read only)")
    p.add_argument("--platform", choices=["kaggle", "colab", "both"], default="both")
    p = add("canary", cmd_canary, "write the canary test project into an empty folder")
    p.add_argument("--dir", required=True, help="new or empty folder")
    p.add_argument("--username", help="your Kaggle username (else KAGGLE_USERNAME or `kaggle config view`)")
    p.add_argument("--big-mib", dest="big_mib", type=int, default=0, help="also write large random data files (N MiB and N/10 MiB)")
    p = add("plan", cmd_plan, "dry run: stage, summarise, print the plan digest (uploads nothing)")
    p.add_argument("--platform", choices=["kaggle", "colab"], required=True)
    p.add_argument("--name", required=True, help="experiment id, e.g. EXP1_LORA_S42")
    p.add_argument("train_args", nargs=argparse.REMAINDER, help="after `--`: arguments for your training script")
    p = add("submit", cmd_submit, "upload and start the run approved by `plan` (needs --approve)")
    p.add_argument("--platform", choices=["kaggle", "colab"])
    p.add_argument("--approve", help="PLAN-DIGEST printed by `plan`")
    p.add_argument("--approve-data", dest="approve_data", help="DATA-DIGEST, when the data dataset must change")
    for verb, func, help_ in (("status", cmd_status, "show a run's state"), ("logs", cmd_logs, "show a run's logs"),
                              ("watch", cmd_watch, "poll until the run finishes"), ("collect", cmd_collect, "download and verify outputs"),
                              ("cancel", cmd_cancel, "stop a run (needs --yes)"), ("delete", cmd_delete, "delete remote objects (needs --yes)")):
        p = add(verb, func, help_)
        p.add_argument("run_id")
        if verb == "logs":
            p.add_argument("--follow", action="store_true")
        if verb == "watch":
            p.add_argument("--interval", type=float, default=None, help="seconds between status polls (default 15 for Kaggle); for Colab with live logs, the length of one live tick (default 50, max 60)")
            p.add_argument("--max-hours", dest="max_hours", type=float, default=13.0)
            p.add_argument("--no-keepalive", dest="keepalive", action="store_false", help="do not wrap in caffeinate / warn about tmux")
            p.add_argument("--no-logs", dest="logs", action="store_false", help="do not stream the run's log (state changes only)")
        if verb == "collect":
            p.add_argument("--dest")
        if verb in ("cancel", "delete"):
            p.add_argument("--yes", action="store_true", help="the owner confirmed")
    return ap


def _stop_cleanly_on_termination() -> None:
    """On SIGTERM/SIGHUP behave like Ctrl-C: the CLI call in flight is killed and locks are released."""
    def interrupt(signum, frame):
        for name in ("SIGTERM", "SIGHUP"):  # one stop is enough: `uv run` forwards a second copy (seen for real)
            sig = getattr(signal, name, None)
            if sig is not None:
                try:
                    signal.signal(sig, signal.SIG_IGN)
                except (ValueError, OSError):
                    pass
        raise KeyboardInterrupt
    for name in ("SIGTERM", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is None or signal.getsignal(sig) == signal.SIG_IGN:  # respect nohup
            continue
        try:
            signal.signal(sig, interrupt)
        except (ValueError, OSError):
            pass


def main(argv: list[str] | None = None) -> int:
    try:
        ns = build_parser().parse_args(argv)
    except SystemExit as e:  # argparse usage errors and --help
        return e.code if isinstance(e.code, int) else EXIT_OK
    _stop_cleanly_on_termination()
    try:  # show every line at once, also when piped into another program or a file
        sys.stdout.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass
    try:
        return ns.func(ns) or EXIT_OK
    except BrokenPipeError:  # e.g. `cr quota | head -1`: the reader went away, which is not an error
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())  # so the final flush at exit cannot fail again
        except (OSError, ValueError):
            pass
        return EXIT_OK
    except KeyboardInterrupt:
        print("cloud-runs: interrupted; the command-line call it had started was stopped. Remote runs keep going.", file=sys.stderr)
        return 130
    except CloudRunsError as e:
        print(f"cloud-runs: {scrub(str(e))}", file=sys.stderr)
        return e.exit_code


if __name__ == "__main__":
    sys.exit(main())
