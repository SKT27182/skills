"""cloud-runs Colab backend: remote snippets (pure strings) and ColabBackend (drives the official `colab` CLI).

No SSH, no tunnels, no browser, no secrets. Training runs as a detached process on the VM; this machine polls it,
pulls checkpoints in verified chunks, and stops the VM only after the outputs are verified locally.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import posixpath
import re
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from common import collect_workdir, keep_failed, publish_verified
from common import (DEFAULT_CHUNK_BYTES, CliResult, accelerator_kind, ChunkInfo, CloudRunsError, ConfigError, RefusedError, RemoteError, VerifyError, check_approval,
                    colab_argv, extract_tar_safely, git_info, join_chunks, list_receipts, read_chunk, read_receipt, registry_fields, run_cli, run_dir,
                    scrub, split_manifest, stream_cli, submit_lock, update_receipt, write_receipt)
from common import _sha256_file
from common import plan_digest as common_plan_digest

SCRIPTS_DIR = Path(__file__).resolve().parent
MARK = "CLOUDRUNS_JSON:"
OFFSET_MARK = "CLOUDRUNS_OFFSET:"
PROTECTED = {"collect_failed", "remote_deleted", "cancelled"}  # records that a later poll must not overwrite
RETRYABLE = {"staged", "launching", "error", "vm_lost"}  # submit may be repeated from these if the trainer never started
# limits for one remote call. `colab exec --timeout` did not stop a kernel that never answered (seen for real),
# so every CLI process also gets a hard wall-clock limit.
SHORT_S, LONG_S, NEW_VM_S = 60, 900, 600
SLOW_TRANSFER_BPS = 512 * 1024  # assume at least 0.5 MB/s when sizing a transfer's time limit
RETRIES = 3  # safe-to-repeat remote steps survive a lost connection; the training launch is never repeated blindly
READY_SNIPPET_OUT = {"ready": True}
LOST_AFTER_FAILED_POLLS = 3
_CPU_SHAPES = {"none", "cpu"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _iso(epoch) -> str | None:
    """The runner's own end time (epoch seconds) as ISO text, so a re-collect never moves it."""
    try:
        return datetime.fromtimestamp(float(epoch), timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError):
        return None


def _progress(msg: str) -> None:
    """Progress of a long step, on stderr so the result lines on stdout stay machine-readable."""
    import sys
    print(f"cloud-runs: {msg}", file=sys.stderr, flush=True)


def limit_for(n_bytes: int) -> float:
    """Seconds allowed to move or assemble n bytes: a short floor plus time at a slow 0.5 MB/s, never above LONG_S."""
    return min(LONG_S, round(SHORT_S + n_bytes / SLOW_TRANSFER_BPS, 1))


def parse_marker(stdout: str) -> dict:
    """Last `CLOUDRUNS_JSON:` line printed by a remote snippet, parsed."""
    for line in reversed((stdout or "").splitlines()):
        if line.startswith(MARK):
            try:
                return json.loads(line[len(MARK):])
            except ValueError as e:
                raise RemoteError(f"remote code returned unreadable JSON: {scrub(line[:200])}") from e
    raise RemoteError("remote code returned no result: " + scrub((stdout or "").strip()[-300:]))


def session_name(run_id: str, project: str | os.PathLike | None = None) -> str:
    """cr-<readable part>-<hash of the run id and project folder>: runs whose ids differ only in punctuation, and two
    projects that happen to use the same run id, never share a VM."""
    slug = re.sub(r"[^a-z0-9]+", "-", run_id.lower()).strip("-")[:30].strip("-")
    key = run_id if project is None else f"{os.path.realpath(project)}\n{run_id}"
    return f"cr-{slug}-{hashlib.sha256(key.encode()).hexdigest()[:6]}"


# ---------------------------------------------------------------- remote snippets (plain stdlib Python, run on the VM)

def launcher_snippet(work: str) -> str:
    return f'''import json, os, subprocess, sys
work = {work!r}
pid_file = os.path.join(work, "run.pid")
if os.path.exists(pid_file) or os.path.exists(os.path.join(work, "run.started")):  # this run's trainer was already started
    text = ""
    if os.path.exists(pid_file):
        with open(pid_file) as f:
            text = f.read().strip()
    print({MARK!r} + json.dumps({{"pid": int(text) if text.isdigit() else None, "adopted": True}}))
    raise SystemExit(0)
with open(os.path.join(work, "run.log"), "ab") as log:  # the trainer keeps its own copy of the handle
    p = subprocess.Popen([sys.executable, os.path.join(work, "remote_runner.py"), "--config", os.path.join(work, "run.json")],
                         stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True, cwd=work)
with open(pid_file, "w") as f:
    f.write(str(p.pid))
print({MARK!r} + json.dumps({{"pid": p.pid}}))
'''


def _poll_defs(work: str, out_dir: str) -> str:
    return f'''import json, os, re
work, out = {work!r}, {out_dir!r}

def alive(pid):
    if pid is None:
        return False
    try:
        r = os.waitpid(pid, os.WNOHANG)
        if r[0] == pid:
            return False
    except ChildProcessError:
        pass
    except OSError:
        pass
    try:
        with open("/proc/%d/stat" % pid) as f:
            stat = f.read()
        return stat.rsplit(")", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, IndexError):
        pass
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False

def lock_held():
    """The runner holds an exclusive lock on run.lock for its whole life (covers a pid file left empty by a lost launch)."""
    import fcntl
    try:
        f = open(os.path.join(work, "run.lock"), "a")
    except OSError:
        return False
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(f, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        f.close()

pid_file = os.path.join(work, "run.pid")
launched = os.path.exists(pid_file) or os.path.exists(os.path.join(work, "run.started"))
_text = ""
if os.path.exists(pid_file):
    with open(pid_file) as _f:
        _text = _f.read().strip()
pid = int(_text) if _text.isdigit() else None

def is_running():
    return alive(pid) if pid is not None else (launched and lock_held())
'''


def _poll_report(extra: str = "") -> str:
    return f'''is_alive = is_running()  # decided first: a runner that ends while we read its files must not look like a crash
status = None
sp = os.path.join(out, "runner_status.json")
if os.path.exists(sp):
    try:
        with open(sp) as f:
            status = json.load(f)
        status.pop("env", None)
    except ValueError:
        status = None
tail = []
lp = os.path.join(work, "run.log")
if os.path.exists(lp):
    with open(lp, "rb") as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 4096))
        tail = f.read().decode("utf-8", "replace").splitlines()[-20:]

def size_of(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    return sum(os.path.getsize(os.path.join(d, n)) for d, _, ns in os.walk(path) for n in ns)

ck = None
cdir = os.path.join(out, "checkpoints")
if os.path.isdir(cdir):
    entries = [os.path.join(cdir, n) for n in os.listdir(cdir) if not n.startswith(".")]
    if entries:
        newest = max(entries, key=os.path.getmtime)
        nums = re.findall(r"\\d+", os.path.basename(newest))
        ck = {{"name": os.path.basename(newest), "path": newest, "is_dir": os.path.isdir(newest), "size": size_of(newest),
               "mtime": os.path.getmtime(newest), "step": int(nums[-1]) if nums else None}}
print({MARK!r} + json.dumps({{{extra}"launched": launched, "alive": is_alive, "summary": os.path.exists(os.path.join(out, "run_summary.json")),
                              "status": status, "log_tail": tail, "checkpoint": ck}}))
'''


def poll_snippet(work: str, out_dir: str) -> str:
    return _poll_defs(work, out_dir) + _poll_report()


def follow_snippet(work: str, out_dir: str, offset: int, window_s: float) -> str:
    """Print new log lines as they appear for up to window_s seconds (or until the run ends), then report like a poll."""
    loop = f'''import sys, time
offset, deadline = {int(offset)!r}, time.time() + {float(window_s)!r}
log_path = os.path.join(work, "run.log")
MAX = 1 << 20

def complete_utf8(data):
    """Drop a multi-byte character cut off at the end of a read (it is sent whole next time)."""
    for back in range(1, min(4, len(data)) + 1):
        b = data[-back]
        if b < 0x80:
            return data
        if b >= 0xC0:
            need = 2 if b < 0xE0 else 3 if b < 0xF0 else 4
            return data if back >= need else data[:-back]
    return data

dangling, reported = False, offset
while True:
    running = is_running()
    while os.path.exists(log_path):  # a finished run is drained to the end; a running one gets what is there now
        with open(log_path, "rb") as f:
            f.seek(offset)
            data = f.read(MAX)
        full = len(data) == MAX
        if running and not full:  # hold back a half-written line; a \\r (progress bar) also ends a line
            data = data[:max(data.rfind(b"\\n"), data.rfind(b"\\r")) + 1]
        data = complete_utf8(data)
        if not data:
            break
        offset += len(data)
        sys.stdout.write(data.decode("utf-8", "replace"))
        dangling = not data.endswith((b"\\n", b"\\r"))
        if dangling and not full:  # a full read continues with the next one
            sys.stdout.write("\\n")
            dangling = False
        sys.stdout.flush()
        if not full:
            break
    if dangling:  # a huge unfinished line: end it here so the result marker starts on its own line
        sys.stdout.write("\\n")
        sys.stdout.flush()
        dangling = False
    if offset != reported:  # lets this machine resume exactly here if the tick fails later (no repeated lines)
        sys.stdout.write({OFFSET_MARK!r} + str(offset) + "\\n")
        sys.stdout.flush()
        reported = offset
    if not running or time.time() >= deadline:
        break
    time.sleep(0.5)
'''
    return _poll_defs(work, out_dir) + loop + _poll_report('"offset": offset, ')


def chunk_snippet(path: str, chunk_bytes: int, scratch: str | None = None) -> str:
    return f'''import hashlib, json, os, tarfile
path, n, scratch = {path!r}, {chunk_bytes!r}, {scratch!r}
created = None
if os.path.isdir(path):
    base = scratch or os.path.dirname(path.rstrip("/"))
    os.makedirs(base, exist_ok=True)
    target = os.path.join(base, os.path.basename(path.rstrip("/")) + ".tar")
    with tarfile.open(target, "w") as t:
        t.add(path, arcname=".")
    created = target
else:
    target = path
parts = os.path.join(scratch or os.path.dirname(target), os.path.basename(target) + ".parts")
if os.path.isdir(parts):
    import shutil
    shutil.rmtree(parts)
os.makedirs(parts)
manifest, whole, i = [], hashlib.sha256(), 0
with open(target, "rb") as f:
    while True:
        block = f.read(n)
        if not block:
            break
        with open(os.path.join(parts, "part-%05d" % i), "wb") as o:
            o.write(block)
        manifest.append({{"index": i, "size": len(block), "sha256": hashlib.sha256(block).hexdigest()}})
        whole.update(block)
        i += 1
print({MARK!r} + json.dumps({{"target": target, "parts": parts, "created": created, "manifest": manifest,
                              "sha256": whole.hexdigest(), "size": sum(m["size"] for m in manifest)}}))
'''


def cleanup_snippet(paths: list[str]) -> str:
    return f'''import json, os, shutil
removed = 0
for p in {list(paths)!r}:
    if os.path.isdir(p):
        shutil.rmtree(p)
        removed += 1
    elif os.path.exists(p):
        os.remove(p)
        removed += 1
print({MARK!r} + json.dumps({{"removed": removed}}))
'''


def assemble_snippet(dest: str, manifest: list[dict], expected_sha256: str | None = None) -> str:
    return f'''import hashlib, json, os, shutil
dest, manifest, expected = {dest!r}, {list(manifest)!r}, {expected_sha256!r}
parts = dest + ".parts"
if expected and os.path.isfile(dest):
    h = hashlib.sha256()
    with open(dest, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    if h.hexdigest() == expected:  # already assembled by an earlier attempt whose reply was lost
        print({MARK!r} + json.dumps({{"ok": True, "sha256": expected}}))
        raise SystemExit(0)
os.makedirs(os.path.dirname(dest), exist_ok=True)
tmp = dest + ".assembling"
whole, bad = hashlib.sha256(), None
with open(tmp, "wb") as out:
    for m in manifest:
        with open(os.path.join(parts, "part-%05d" % m["index"]), "rb") as part:
            block = part.read()
        if len(block) != m["size"] or hashlib.sha256(block).hexdigest() != m["sha256"]:
            bad = m["index"]
            break
        out.write(block)
        whole.update(block)
if bad is not None:
    os.remove(tmp)
    print({MARK!r} + json.dumps({{"ok": False, "bad_chunk": bad}}))
else:
    os.replace(tmp, dest)
    shutil.rmtree(parts, ignore_errors=True)
    print({MARK!r} + json.dumps({{"ok": True, "sha256": whole.hexdigest()}}))
'''


def mkdir_snippet(dirs: list[str]) -> str:
    return f'''import json, os
for d in {list(dirs)!r}:
    os.makedirs(d, exist_ok=True)
print({MARK!r} + json.dumps({{"ok": True}}))
'''


def log_snippet(work: str, offset: int) -> str:
    return f'''import json, os
path, offset = os.path.join({work!r}, "run.log"), {int(offset)!r}
text, new = "", offset
if os.path.exists(path):
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read(65536)
        if len(data) == 65536:  # never cut a multi-byte character in two: the rest comes with the next read
            for back in range(1, 5):
                b = data[-back]
                if b < 0x80:
                    break
                if b >= 0xC0:
                    need = 2 if b < 0xE0 else 3 if b < 0xF0 else 4
                    if back < need:
                        data = data[:-back]
                    break
        new = offset + len(data)
        text = data.decode("utf-8", "replace")
print({MARK!r} + json.dumps({{"offset": new, "text": text}}))
'''


# ---------------------------------------------------------------- backend

class ColabBackend:
    def __init__(self, cfg, cli=run_cli, sleep=time.sleep, remote_root: str = "/content",
                 chunk_bytes: int = DEFAULT_CHUNK_BYTES, skip_pip: bool = False):
        if cfg.colab is None:
            raise ConfigError("compute.toml has no [colab] section")
        self.cfg, self.c, self.project = cfg, cfg.colab, Path(cfg.project)
        self.cli, self.sleep, self.chunk_bytes, self.skip_pip = cli, sleep, chunk_bytes, skip_pip
        self.ready_timeout_s, self.hard_grace_s = 45, 30
        root = remote_root.rstrip("/")
        self.root, self.work = root, f"{root}/cloud-runs"
        self.mount, self.scratch = f"{self.work}/mount", f"{self.work}/transfer"
        self.input_dir, self.out_dir = f"{root}/input", f"{root}/out"
        self._last_poll: dict[str, dict] = {}
        self._log_offsets: dict[str, int] = {}
        self._last_pull: dict[str, float] = {}
        self._last_window: dict[str, float] = {}  # length of the last live tick, per run

    @property
    def poll_interval_s(self) -> float:
        return self.c.checkpoint_poll_min * 60

    # -- plumbing
    def _c(self, *args: str, check: bool = True, raw: bool = False, limit: float = SHORT_S):
        kw = {"check": check, "timeout": limit + self.hard_grace_s, "stop_on_lost_connection": True}
        if raw:  # machine-readable output: scrubbing could corrupt the JSON we are about to parse
            kw["scrub_output"] = False
        try:
            return self.cli(colab_argv(*args), **kw)
        except RemoteError:
            if check:
                raise
            return CliResult(list(args), 124, "", "timed out")  # an unchecked probe that hangs is just "not answering"

    def _retry(self, fn):
        """Run a safe-to-repeat step, retrying lost connections and hangs. A missing session is final."""
        for attempt in range(RETRIES):
            try:
                return fn()
            except RemoteError as e:
                if "not found" in str(e).lower() or attempt == RETRIES - 1:
                    raise
                self.sleep(2 * (attempt + 1))

    def _exec(self, session: str, code: str, timeout: float = SHORT_S) -> str:
        fd, path = tempfile.mkstemp(suffix=".py", prefix="cloud-runs-")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(code)
            return self._c("exec", "-s", session, "-f", path, "--timeout", str(timeout), raw=True, limit=timeout).stdout
        finally:
            os.unlink(path)

    def _exec_json(self, session: str, code: str, timeout: float = SHORT_S, retry: bool = True) -> dict:
        once = lambda: parse_marker(self._exec(session, code, timeout))
        return self._retry(once) if retry else once()

    def _ensure_kernel(self, session: str) -> None:
        """A new VM's kernel can fail to answer at all. Ping it; restart and retry a couple of times before giving up."""
        ping = f"import json\nprint({MARK!r} + json.dumps({READY_SNIPPET_OUT!r}))\n"
        last = None
        for attempt in range(3):
            try:
                self._exec_json(session, ping, timeout=self.ready_timeout_s, retry=False)
                return
            except RemoteError as e:
                last = e
                if attempt < 2:
                    self._c("restart-kernel", "-s", session, check=False)
        raise RemoteError(f"the Colab VM '{session}' is up but its kernel did not answer after 3 tries ({str(last).splitlines()[0]})")

    def _session_state(self, session: str) -> str:
        """'present', 'absent' (Colab says it does not exist) or 'unknown' (no clear answer: timeout, network)."""
        res = self._c("status", "-s", session, check=False)
        if res.returncode == 0:
            return "present"
        return "absent" if "not found" in f"{res.stdout}\n{res.stderr}".lower() else "unknown"

    def _accel_flags(self) -> list[str]:
        shape = self.c.accelerator
        if shape.lower() in _CPU_SHAPES:
            return []
        if shape.upper().startswith(("V5E", "V6E")):
            return ["--tpu", shape.upper()]
        return ["--gpu", shape.upper()]

    def _upload_file(self, session: str, local: Path, remote: str) -> None:
        manifest = split_manifest(local, self.chunk_bytes)
        parts = remote + ".parts"
        self._exec_json(session, mkdir_snippet([parts, posixpath.dirname(remote)]))
        whole = hashlib.sha256()
        with tempfile.TemporaryDirectory() as td:
            for info in manifest:
                block = read_chunk(local, info.index, self.chunk_bytes)
                whole.update(block)
                p = Path(td) / f"part-{info.index:05d}"
                p.write_bytes(block)
                self._retry(lambda: self._c("upload", "-s", session, str(p), f"{parts}/part-{info.index:05d}", limit=limit_for(info.size)))
                p.unlink()
        res = self._exec_json(session, assemble_snippet(remote, [dataclasses.asdict(m) for m in manifest], whole.hexdigest()),
                              timeout=limit_for(sum(m.size for m in manifest)))
        if not res.get("ok"):
            raise VerifyError(f"upload of {local.name} failed verification on the VM (chunk {res.get('bad_chunk')})")
        if res.get("sha256") != whole.hexdigest():
            raise VerifyError(f"upload of {local.name}: checksum mismatch after assembling on the VM")

    def _download_file(self, session: str, remote: str, local: Path) -> dict:
        res = self._exec_json(session, chunk_snippet(remote, self.chunk_bytes, self.scratch), timeout=LONG_S)
        manifest = [ChunkInfo(**m) for m in res["manifest"]]

        def fetch(info: ChunkInfo) -> bytes:
            block = b""
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td) / "part"
                for _ in range(3):  # re-download a bad chunk instead of restarting the whole file
                    self._retry(lambda: self._c("download", "-s", session, f"{res['parts']}/part-{info.index:05d}", str(tmp),
                                                limit=limit_for(info.size)))
                    block = tmp.read_bytes()
                    if len(block) == info.size and hashlib.sha256(block).hexdigest() == info.sha256:
                        return block
            return block

        try:
            join_chunks(local, manifest, fetch, expected_sha256=res["sha256"])
        finally:
            try:
                self._exec(session, cleanup_snippet([res["parts"], *([res["created"]] if res["created"] else [])]))
            except RemoteError:
                pass  # leftovers on the VM are harmless; never mask the real error
        return res

    # -- doctor / quota
    def usage(self) -> str:
        return self._c("usage").stdout.strip()

    def doctor(self) -> list[tuple[str, bool, str]]:
        import shutil
        out = [("uv", bool(shutil.which("uvx") or shutil.which("uv")), "found" if (shutil.which("uvx") or shutil.which("uv")) else "install uv (references/setup.md)")]
        res = self._c("usage", check=False)
        if res.returncode == 0:
            first = res.stdout.strip().splitlines()[:1]
            detail = scrub(first[0]) if first else "signed in"
            if re.search(r"balance:\s*0(\.0+)?\s*compute units", res.stdout, re.I):
                detail += " (no compute units: free-tier limits apply; paid GPUs are unavailable and VMs can be reclaimed sooner)"
            out.append(("colab login / usage", True, detail))
        else:
            first = (res.stderr.strip() or res.stdout.strip()).splitlines()[:1]
            out.append(("colab login / usage", False, scrub(first[0]) if first else f"exit {res.returncode}; sign in with any `colab` command"))
        return out

    def quota(self) -> dict | None:
        res = self._c("usage", check=False)
        return {"usage": res.stdout.strip()} if res.returncode == 0 and res.stdout.strip() else None

    def remote_inventory(self, limit: int = 20) -> dict:
        """Colab VMs this project started (from receipts) and whether each still exists. A VM that is still up costs units."""
        sessions, seen = [], set()
        for rec in list_receipts(self.project):
            session = rec.get("session")
            if rec.get("platform") != "colab" or not session or session in seen:
                continue
            seen.add(session)
            if len(sessions) >= limit:
                break
            sessions.append({"run_id": rec.get("run_id"), "session": session, "receipt_status": rec.get("status"),
                             "alive": self._c("status", "-s", session, check=False).returncode == 0})
        return {"sessions": sessions, "foreign": self._foreign_sessions({sess["session"] for sess in sessions})}

    def _foreign_sessions(self, ours: set) -> list[dict]:
        """Every active VM on the account that this project did not start (e.g. a browser notebook). Read only."""
        res = self._c("sessions", check=False)
        if res.returncode != 0:
            return []
        out = []
        for line in res.stdout.splitlines():
            m = re.match(r"^\[(?P<name>[^\]]*)\]\s+(?P<endpoint>\S+)\s*\|\s*Hardware:\s*(?P<hardware>[^|]+)", line.strip())
            if m and m.group("name") not in ours:
                out.append({"name": m.group("name"), "endpoint": m.group("endpoint"), "hardware": m.group("hardware").strip()})
        return out

    def remote_data_digest(self):
        return None  # every Colab VM starts empty: data is re-sent each run

    # -- submit
    def submit(self, plan: dict, code, data, approve: str | None, approve_data: str | None) -> dict:
        check_approval(plan, approve, approve_data)
        if plan.get("platform") != "colab":
            raise RefusedError("this plan is not a colab plan")
        if code.digest != plan["code_digest"] or data.digest != plan["data_digest"]:
            raise RefusedError("files changed since the plan was made; run `plan` again and re-approve")
        with submit_lock(self.project, plan["run_id"]):
            return self._submit_locked(plan, code, data)

    def _vm_hint(self, session: str, run_id: str) -> str:
        try:
            exists = self._session_state(session) != "absent"
        except CloudRunsError:
            exists = True
        if not exists:
            return ""
        return (f" The Colab VM '{session}' may still be running and spending compute units: "
                f"`cancel {run_id} --yes` stops it.")

    def _launched(self, session: str) -> bool:
        """Has this run's trainer been started on the VM already (even if it has finished since)? A probe that gets no
        answer is not a "no": launching on a guess could start the training twice, so it refuses instead."""
        try:
            return bool(self._exec_json(session, poll_snippet(self.work, self.out_dir), timeout=SHORT_S).get("launched"))
        except RemoteError as e:
            raise RemoteError(f"could not check whether this run's trainer already started on the VM ({str(e).splitlines()[0]}); "
                              "nothing was launched. Run the same `submit` again in a moment") from e

    def _submit_locked(self, plan: dict, code, data) -> dict:
        run_id = plan["run_id"]
        try:
            existing = read_receipt(self.project, run_id)
        except ConfigError:
            existing = None
        if existing and not (existing.get("status") in ("staged", "launching")
                             or (existing.get("status") in RETRYABLE and not existing.get("start_time"))):
            raise RefusedError(f"run {run_id} was already submitted (status: {existing.get('status')}); use a new attempt")
        this_plan = common_plan_digest(plan)
        if existing and existing.get("plan_digest") and existing["plan_digest"] != this_plan:
            # same run id (name, attempt, code) but other args, data or hardware: never adopt or reuse that run's trainer
            raise RefusedError(f"run {run_id} was already started with a different plan (other args, data or hardware). "
                               f"Stop its VM with `cancel {run_id} --yes` if it is not needed, or run `plan` again (it gives a new attempt number)")

        session = (existing or {}).get("session") or session_name(run_id, self.project)
        if existing and existing.get("status") == "launching" and self._launched(session):
            # the launch reached the VM but its reply was lost: adopt that trainer, never start a second one
            return update_receipt(self.project, run_id, status="submitted", start_time=existing.get("start_time") or _now(), session=session)

        write_receipt(self.project, run_id, {
            "schema": 1, "experiment_id": plan["name"], "run_id": run_id, "platform": "colab", "status": "staged",
            "hardware_requested": plan["accelerator"], "args": plan["args"], "entrypoint": plan["entrypoint"],
            "code_digest": code.digest, "data_digest": data.digest, "plan_digest": this_plan,
            "requirements_digest": plan["requirements_digest"], "start_time": None, "end_time": None,
            "dataset_refs": None, "kernel_ref": None, "session": session, "hardware_observed": None, "gpu_hours": None,
            "env": None, "outputs": [], "resumed_from_step": None, "local_log_path": None, "git": git_info(self.project),
        })
        try:
            vm = self._session_state(session)
            if vm == "unknown":
                raise RemoteError(f"could not check whether the Colab VM '{session}' exists (no clear answer from Colab); "
                                  "run the same `submit` again in a moment")
            if vm == "absent":
                try:
                    self._c("new", "-s", session, *self._accel_flags(), limit=NEW_VM_S)
                except RemoteError as e:
                    raise RemoteError(f"{e}\nColab may still have allocated a VM for this request. Run `remote` and look for a session "
                                      f"named {session} or one you do not recognise; it is not stopped automatically. Then run the "
                                      f"same `submit` again (it reuses that VM)") from e
            self._ensure_kernel(session)
            self._exec_json(session, mkdir_snippet([self.work, f"{self.mount}/code", f"{self.mount}/data", self.input_dir, self.out_dir]))
            self._upload_file(session, SCRIPTS_DIR / "remote_runner.py", f"{self.work}/remote_runner.py")
            for kind, bundle in (("code", code), ("data", data)):
                if kind == "data" and not bundle.files:
                    continue
                self._upload_file(session, bundle.tar_path, f"{self.mount}/{kind}/bundle.tar")
                for marker in sorted(bundle.tar_path.parent.glob(f"CLOUD_RUNS_{kind.upper()}.*.json")):
                    self._upload_file(session, marker, f"{self.mount}/{kind}/{marker.name}")
            run_cfg = {"entrypoint": plan["entrypoint"], "args": plan["args"], "requirements": self.cfg.run.requirements,
                       "input_root": self.mount, "input_dir": self.input_dir, "out_dir": self.out_dir, "skip_pip": self.skip_pip,
                       "code_digest": code.digest, **({"data_digest": data.digest} if data.files else {}),
                       "expect": {"gpu": accelerator_kind(self.c.accelerator) == "gpu", "tpu": accelerator_kind(self.c.accelerator) == "tpu"},
                       "allow_cpu_fallback": self.cfg.run.allow_cpu_fallback}
            with tempfile.TemporaryDirectory() as td:
                p = Path(td) / "run.json"
                p.write_text(json.dumps(run_cfg))
                self._upload_file(session, p, f"{self.work}/run.json")
            update_receipt(self.project, run_id, status="launching")  # from here a retry must check before launching again
            if not self._launched(session):
                self._exec_json(session, launcher_snippet(self.work), retry=False)
        except (RemoteError, VerifyError) as e:
            raise type(e)(f"{e}.{self._vm_hint(session, run_id)}") from e
        return update_receipt(self.project, run_id, status="submitted", start_time=_now(), session=session)

    # -- run state
    def _session(self, run_id: str) -> tuple[str, dict]:
        rec = read_receipt(self.project, run_id)
        if not rec.get("session"):
            raise RefusedError(f"run {run_id} has no Colab session yet (status: {rec.get('status')})")
        return rec["session"], rec

    def status(self, run_id: str) -> str:
        session, rec = self._session(run_id)
        final = self._final_state(rec)
        if final:
            return final
        try:
            poll = self._exec_json(session, poll_snippet(self.work, self.out_dir), timeout=SHORT_S, retry=False)
        except RemoteError:
            return self._poll_failed(run_id, session, rec)
        return self._apply_poll(run_id, rec, poll)

    @staticmethod
    def _final_state(rec: dict) -> str | None:
        """A state this machine decided on purpose; the VM is gone by design, so it is never asked again."""
        if rec.get("status") == "complete" and rec.get("collected_at"):
            return "complete"  # collected and verified, then the VM was stopped
        if rec.get("status") in ("cancelled", "remote_deleted"):
            return "cancelled"  # stopped with `cancel` / `delete`
        return None

    def follow(self, run_id: str, out=None, window: float = 10) -> str:
        """One live tick: stream new log lines for up to `window` seconds, then return the state (like `status`)."""
        session, rec = self._session(run_id)
        final = self._final_state(rec)
        if final:
            return final
        self._last_window[run_id] = window
        code = follow_snippet(self.work, self.out_dir, self._log_offsets.get(run_id, 0), window)
        marker: list[str] = []

        def keep_marker(line: str) -> str:
            if line.startswith(OFFSET_MARK):
                try:
                    self._log_offsets[run_id] = int(line[len(OFFSET_MARK):].strip())
                except ValueError:
                    pass
                return ""
            if line.startswith(MARK):
                marker.append(line)
                return ""
            return line

        fd, path = tempfile.mkstemp(suffix=".py", prefix="cloud-runs-")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(code)
            limit = window + SHORT_S
            errors: list[str] = []
            rc = stream_cli(colab_argv("exec", "-s", session, "-f", path, "--timeout", str(limit)), out=out,
                            transform=keep_marker, timeout=limit + self.hard_grace_s, errors=errors,
                            stop_on_lost_connection=True)
            if rc != 0 or not marker:
                why = next((e.strip() for e in reversed(errors) if e.strip() and e.strip()[0] not in "│╭╰─"), f"exit {rc}")
                _progress(f"live log tick failed ({why[:160]}); retrying")
                return self._poll_failed(run_id, session, rec)
            poll = parse_marker(marker[-1])
        except RemoteError:
            return self._poll_failed(run_id, session, rec)
        finally:
            os.unlink(path)
        self._log_offsets[run_id] = poll["offset"]
        return self._apply_poll(run_id, rec, poll)

    def _poll_failed(self, run_id: str, session: str, rec: dict) -> str:
        fails = int(rec.get("poll_failures", 0)) + 1
        update_receipt(self.project, run_id, poll_failures=fails)
        # one failed poll is a blip; only repeated failures plus a missing session count as a lost VM
        if fails >= LOST_AFTER_FAILED_POLLS and self._session_state(session) == "absent":  # never on a mere timeout
            if rec.get("status") not in PROTECTED:
                update_receipt(self.project, run_id, status="vm_lost")
            return "lost"
        return "unknown"

    def _apply_poll(self, run_id: str, rec: dict, poll: dict) -> str:
        if rec.get("poll_failures"):
            update_receipt(self.project, run_id, poll_failures=0)
        self._last_poll[run_id] = poll
        if not rec.get("start_time"):
            if not poll["launched"]:
                return "not-started"  # submit never got as far as launching: record nothing, so it can be retried
            update_receipt(self.project, run_id, start_time=_now())  # launched, but the reply to submit was lost
        if poll["alive"]:
            return "running"
        rs = poll["status"]
        state = "complete" if (poll["summary"] and rs and rs.get("state") == "complete") else "error"
        if rec.get("status") not in PROTECTED:
            update_receipt(self.project, run_id, status=state)
        return state

    def on_poll(self, run_id: str) -> None:
        """Called by `watch` after each poll: pull the newest checkpoint if it is new."""
        session, rec = self._session(run_id)
        poll = self._last_poll.get(run_id) or {}
        ck = poll.get("checkpoint")
        if not ck:
            return
        key = f"{ck['name']}@{ck['mtime']}"
        if (rec.get("last_checkpoint") or {}).get("key") == key:
            return
        # checkpoints are pulled at the configured cadence; a tick landing just short of it counts (one tick of slack),
        # otherwise the pull waits a whole extra tick and comes at about twice the interval
        slack = self._last_window.get(run_id, 0.0)
        if run_id in self._last_pull and time.monotonic() - self._last_pull[run_id] < self.c.checkpoint_poll_min * 60 - slack:
            return
        local = run_dir(self.project, run_id) / "checkpoints" / (ck["name"] + (".tar" if ck["is_dir"] else ""))
        self._download_file(session, ck["path"], local)
        self._last_pull[run_id] = time.monotonic()
        update_receipt(self.project, run_id, last_checkpoint={"key": key, "name": ck["name"], "step": ck["step"],
                                                              "local": str(local), "size": ck["size"], "pulled_at": _now()})

    def logs(self, run_id: str, follow: bool = False, window: float = 50) -> None:
        session, _ = self._session(run_id)
        if follow:  # the same live ticks as `watch`: lines arrive about a second after they are printed
            self._log_offsets[run_id] = 0
            while self.follow(run_id, window=window) in ("running", "unknown"):
                pass
            return
        offset = 0
        while True:
            res = self._exec_json(session, log_snippet(self.work, offset), timeout=SHORT_S)
            print(scrub(res["text"]), end="", flush=True)
            if res["offset"] <= offset:
                break
            offset = res["offset"]

    def collect(self, run_id: str, dest: Path) -> dict:
        session, rec = self._session(run_id)
        state = self.status(run_id)
        if state == "running":
            raise RefusedError(f"run {run_id} is still running; wait for `watch` to finish before collecting")
        if state == "not-started":
            raise RefusedError(f"run {run_id} never started on the VM, so there is nothing to collect: run the same `submit` again, "
                               f"or `cancel {run_id} --yes` to stop the VM")
        dest = Path(dest)
        if rec.get("collected_at"):
            raise RefusedError(f"run {run_id} was already collected and verified into {rec.get('output_dir') or 'its outputs folder'}, "
                               "and its VM was stopped; there is nothing left to download")
        keep = f" The Colab VM '{session}' was left running so the files can still be recovered; stop it with `cancel {run_id} --yes` when done."
        work = collect_workdir(self.project, run_id)  # verified here; only a verified download reaches dest
        try:
            try:
                with tempfile.TemporaryDirectory() as td:
                    tar = Path(td) / "out.tar"
                    self._download_file(session, self.out_dir, tar)
                    names = extract_tar_safely(tar, work)
                try:
                    log_local = run_dir(self.project, run_id) / "run.log"
                    self._download_file(session, f"{self.work}/run.log", log_local)
                except (RemoteError, VerifyError):
                    log_local = None
            except VerifyError as e:
                update_receipt(self.project, run_id, status="collect_failed")
                raise VerifyError(f"{e}. {dest} was not changed.{keep}") from e
            except RemoteError as e:
                update_receipt(self.project, run_id, status="collect_failed")
                raise RemoteError(f"{e}. {dest} was not changed.{keep}") from e
            outputs = [{"name": n, "size": (work / n).stat().st_size, "sha256": _sha256_file(work / n)} for n in sorted(names)]

            def fail(msg: str):
                kept = keep_failed(work, self.project, run_id)
                update_receipt(self.project, run_id, status="collect_failed", outputs=outputs)
                raise VerifyError(f"run {run_id}: {msg}. The download was kept in {kept} for inspection; {dest} was not changed.{keep}")

            if "run_summary.json" not in names:
                fail("outputs contain no run_summary.json (the training script must write it)")
            env, observed, resumed, rstatus = None, None, None, None
            if "runner_status.json" in names:
                try:
                    rstatus = json.loads((work / "runner_status.json").read_text())
                    env = rstatus.get("env")
                    observed = (env or {}).get("gpus")
                except ValueError:
                    rstatus = None
            if not rstatus or rstatus.get("state") != "complete":
                fail(f"the run did not finish cleanly (runner state: {(rstatus or {}).get('state', 'unknown')})")
            try:
                resumed = json.loads((work / "run_summary.json").read_text()).get("resumed_from_step")
            except (ValueError, AttributeError):
                pass
            publish_verified(work, dest)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        out = update_receipt(self.project, run_id, status="complete", collected_at=_now(), outputs=outputs, hardware_observed=observed, env=env,
                             resumed_from_step=resumed, hardware=(rstatus or {}).get("hardware"), end_time=_iso(rstatus.get("ended")) or _now(),
                             local_log_path=str(log_local or dest), output_dir=str(dest), vm_stopped=False, **registry_fields(rstatus, outputs))
        self._stop(session, run_id, f"outputs collected and verified into {dest}, but")  # only now: everything is here and verified
        out["vm_stopped"] = True
        return out

    def _stop(self, session: str, run_id: str, what: str) -> None:
        """Stop the VM and record it. A VM Colab confirms gone counts as stopped; anything unclear is an error."""
        try:
            self._c("stop", "-s", session)
        except RemoteError as e:
            if self._session_state(session) != "absent":
                update_receipt(self.project, run_id, vm_stopped=False)
                raise RemoteError(f"{what} the VM '{session}' could not be stopped ({str(e).splitlines()[0]}). "
                                  f"Run `cancel {run_id} --yes` again, or stop it with `colab stop -s {session}`.") from e
        update_receipt(self.project, run_id, vm_stopped=True)

    def cancel(self, run_id: str) -> None:
        session, _ = self._session(run_id)
        self._stop(session, run_id, "cancel:")
        update_receipt(self.project, run_id, status="cancelled")

    def delete(self, run_id: str) -> None:
        session, _ = self._session(run_id)
        self._stop(session, run_id, "delete:")  # only this run's session, never --all
        update_receipt(self.project, run_id, status="remote_deleted")
