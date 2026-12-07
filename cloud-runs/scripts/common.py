"""cloud-runs shared code: config, errors, scrubbing, pinned CLI runner.

Stdlib only, Python >= 3.11. Imported by cloud_runs.py and the backends.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tarfile
import threading
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

RUNNER_MEMBER = ".cloud_runs/remote_runner.py"  # where the code bundle carries remote_runner.py

# Pinned official CLIs, run through `uvx` (no global install). Versions verified 2026-12-06.
KAGGLE_CLI_VERSION = "2.2.5"
COLAB_CLI_VERSION = "0.8.1"

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_REFUSED = 3
EXIT_REMOTE = 4
EXIT_VERIFY = 5


class CloudRunsError(Exception):
    exit_code = EXIT_REMOTE


class ConfigError(CloudRunsError):
    exit_code = EXIT_USAGE


class RefusedError(CloudRunsError):
    exit_code = EXIT_REFUSED


class RemoteError(CloudRunsError):
    exit_code = EXIT_REMOTE


class VerifyError(CloudRunsError):
    exit_code = EXIT_VERIFY


# ---------------------------------------------------------------- scrubbing

_SCRUBS = [
    (re.compile(r"KGAT_[A-Za-z0-9]+"), "***"),
    (re.compile(r"(?i)(bearer\s+)[^\s\"']+"), r"\1***"),
    (re.compile(r"(?i)(token=)[^&\s\"']+"), r"\1***"),
    (re.compile(r"ya29\.[A-Za-z0-9_\-.]+"), "***"),
    (re.compile(r"1//[A-Za-z0-9_\-]{6,}"), "***"),
    (re.compile(r"(?i)((?:access_token|refresh_token|client_secret|kaggle_key)[\"']?\s*[:=]\s*[\"']?)[^\"'\s,}]+"), r"\1***"),
    (re.compile(r"(?i)([\"']key[\"']\s*:\s*[\"'])[0-9a-f]{32}"), r"\1***"),  # legacy kaggle.json
    (re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|hf_[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16})\b"),
     "***"),  # well-known API key prefixes (OpenAI-style, Hugging Face, GitHub, AWS)
]

# a flag whose name ENDS in a secret word (`--api-key`, `--hf-token`), not `--max-tokens` or `--tokenizer`
_SECRET_FLAG = re.compile(r"(?i)^--?(?:[a-z0-9]+[-_])*(?:token|secret|password|passwd|api[-_]?key|access[-_]?key)$")


def secret_in_args(args) -> str | None:
    """Why these training arguments look like they carry a credential (never echoing it), or None."""
    args = list(args)
    for i, a in enumerate(args):
        flag, eq, value = a.partition("=")
        if _SECRET_FLAG.match(flag):
            if eq and value:
                return f"{flag} has a value"
            if not eq and i + 1 < len(args) and not args[i + 1].startswith("--"):
                return f"{flag} is followed by a value"
        if scrub(a) != a:
            return f"argument {i + 1} looks like a key or token"
    return None


def scrub(text: str) -> str:
    """Mask anything that looks like a credential. Applied to all CLI output and messages."""
    for pattern, repl in _SCRUBS:
        text = pattern.sub(repl, text)
    return text


# ---------------------------------------------------------------- config

@dataclass(frozen=True)
class RunSection:
    entrypoint: str
    args: tuple[str, ...]
    outputs: tuple[str, ...]
    requirements: str | None
    allow_cpu_fallback: bool = False


@dataclass(frozen=True)
class FileSet:
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()


@dataclass(frozen=True)
class KaggleSection:
    accelerator: str
    internet: bool
    timeout_h: float
    dataset_prefix: str
    username: str | None


@dataclass(frozen=True)
class ColabSection:
    accelerator: str
    checkpoint_poll_min: int


@dataclass(frozen=True)
class Config:
    project: Path
    run: RunSection
    code: FileSet
    data: FileSet
    kaggle: KaggleSection | None
    colab: ColabSection | None


_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_PREFIX_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,30}$")
_ACCEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,40}$")

_ALLOWED = {
    "run": {"entrypoint", "args", "outputs", "requirements", "allow_cpu_fallback"},
    "code": {"include", "exclude"},
    "data": {"include", "exclude"},
    "kaggle": {"accelerator", "internet", "timeout_h", "dataset_prefix", "username"},
    "colab": {"accelerator", "checkpoint_poll_min"},
}


def _check_keys(section: str, table: dict) -> None:
    unknown = sorted(set(table) - _ALLOWED[section])
    if unknown:
        raise ConfigError(f"compute.toml: unknown key(s) in [{section}]: {', '.join(unknown)}")


def _get(section: str, table: dict, key: str, typ, default=..., what: str | None = None):
    if key not in table:
        if default is ...:
            raise ConfigError(f"compute.toml: missing required key {section}.{key}")
        return default
    value = table[key]
    is_bool_wanted = typ is bool
    if not isinstance(value, typ) or (isinstance(value, bool) and not is_bool_wanted):
        label = what or getattr(typ, "__name__", "a different type")
        raise ConfigError(f"compute.toml: {section}.{key} must be {label}")
    return value


def _str_list(section: str, table: dict, key: str, default=()) -> tuple[str, ...]:
    if key not in table:
        return tuple(default)
    value = table[key]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"compute.toml: {section}.{key} must be a list of strings")
    return tuple(value)


def _rel_path(section: str, key: str, value: str) -> str:
    if value.startswith("/") or ".." in Path(value).parts:
        raise ConfigError(f"compute.toml: {section}.{key} must be a relative path inside the project, got {value!r}")
    return value


def load_config(project: Path) -> Config:
    project = Path(project)
    path = project / "compute.toml"
    if not path.is_file():
        raise ConfigError(f"compute.toml not found in {project} (run `cloud_runs.py init`)")
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"compute.toml is not valid TOML: {e}") from e

    for section in raw:
        if section not in _ALLOWED:
            raise ConfigError(f"compute.toml: unknown section [{section}]")
    for required in ("run", "code"):
        if required not in raw:
            raise ConfigError(f"compute.toml: missing required section [{required}]")
    for section, table in raw.items():
        if not isinstance(table, dict):
            raise ConfigError(f"compute.toml: [{section}] must be a table")
        _check_keys(section, table)

    r = raw["run"]
    entry = _get("run", r, "entrypoint", str)
    run = RunSection(
        entrypoint=_rel_path("run", "entrypoint", entry),
        args=_str_list("run", r, "args"),
        outputs=_str_list("run", r, "outputs", ("out/**",)),
        requirements=(_rel_path("run", "requirements", _get("run", r, "requirements", str))
                      if "requirements" in r else None),
        allow_cpu_fallback=_get("run", r, "allow_cpu_fallback", bool, False, what="true or false"),
    )

    def fileset(name: str, required: bool) -> FileSet:
        t = raw.get(name, {})
        inc = _str_list(name, t, "include")
        if required and not inc:
            raise ConfigError(f"compute.toml: missing required key {name}.include")
        for p in (*inc, *_str_list(name, t, "exclude")):
            if p.startswith("/") or ".." in Path(p).parts:
                raise ConfigError(f"compute.toml: {name} pattern {p!r} must stay inside the project")
        return FileSet(include=inc, exclude=_str_list(name, t, "exclude"))

    code, data = fileset("code", True), fileset("data", False)

    kaggle = None
    if "kaggle" in raw:
        k = raw["kaggle"]
        prefix = _get("kaggle", k, "dataset_prefix", str)
        if not _PREFIX_RE.match(prefix):
            raise ConfigError("compute.toml: kaggle.dataset_prefix must be lowercase letters, digits and hyphens (2-31 chars)")
        timeout = _get("kaggle", k, "timeout_h", (int, float), 5, what="a number")
        if isinstance(timeout, bool) or timeout <= 0:
            raise ConfigError("compute.toml: kaggle.timeout_h must be a positive number")
        internet = _get("kaggle", k, "internet", bool, True, what="true or false")
        user = _get("kaggle", k, "username", str, None) if "username" in k else None
        accel = _get("kaggle", k, "accelerator", str)
        if not _ACCEL_RE.match(accel):
            raise ConfigError(f"compute.toml: kaggle.accelerator {accel!r} is not a valid machine shape name")
        kaggle = KaggleSection(
            accelerator=accel,
            internet=internet, timeout_h=float(timeout), dataset_prefix=prefix, username=user)

    colab = None
    if "colab" in raw:
        c = raw["colab"]
        poll = _get("colab", c, "checkpoint_poll_min", int, 10, what="a whole number")
        if isinstance(poll, bool) or poll < 1:
            raise ConfigError("compute.toml: colab.checkpoint_poll_min must be a whole number >= 1")
        accel = _get("colab", c, "accelerator", str)
        if not _ACCEL_RE.match(accel):
            raise ConfigError(f"compute.toml: colab.accelerator {accel!r} is not a valid accelerator name")
        colab = ColabSection(accelerator=accel, checkpoint_poll_min=poll)

    return Config(project=project, run=run, code=code, data=data, kaggle=kaggle, colab=colab)


def accelerator_kind(shape: str) -> str:
    """"none" (CPU), "gpu" or "tpu" for an accelerator name such as NvidiaTeslaT4, T4, TpuV5E8, V5E1."""
    low = shape.lower()
    if low in ("none", "cpu"):
        return "none"
    if low.startswith("tpu") or low.startswith(("v5e", "v6e")):
        return "tpu"
    return "gpu"


def hardware_warning(rec: dict) -> str | None:
    """A WARNING line if the receipt says an accelerator was requested but the machine had none; else None."""
    hw = rec.get("hardware")
    requested = rec.get("hardware_requested") or "none"
    if not hw:
        return None
    from remote_runner import hardware_mismatch
    kind = accelerator_kind(requested)
    msg = hardware_mismatch({"gpu": kind == "gpu", "tpu": kind == "tpu"}, hw)
    if not msg:
        return None
    return (f"WARNING: you requested {requested} but this run {msg}: it ran on the CPU, so any timing or result is not what the "
            "accelerator would give. Check the platform's accelerator support before trusting this run.")


def make_run_id(name: str, attempt: int, digest: str) -> str:
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise ConfigError(f"invalid run name {name!r}: use 1-64 ASCII letters, digits, '_', '-' or '.'")
    return f"{name}-a{attempt}-{digest[:8]}"


# ---------------------------------------------------------------- CLI runner

def kaggle_argv(*args: str) -> list[str]:
    # --with six: kaggle 2.2.5 imports `six` without declaring it (verified; crashes on start otherwise).
    return ["uvx", "--python", "3.12", "--from", f"kaggle=={KAGGLE_CLI_VERSION}", "--with", "six", "kaggle", *args]


def colab_argv(*args: str) -> list[str]:
    return ["uvx", "--from", f"google-colab-cli=={COLAB_CLI_VERSION}", "colab", *args]


@dataclass
class CliResult:
    argv: list[str]
    returncode: int
    stdout: str
    stderr: str


def cli_env(env: dict | None = None) -> dict:
    """Environment for the official CLIs (Python programs): unbuffered, so output reaches us as it happens."""
    return {**(os.environ if env is None else env), "PYTHONUNBUFFERED": "1"}


# The colab CLI prints this when its connection to the VM drops, and then never exits (seen for real: a bare `colab exec`
# hung 120 s after it, and two live-log ticks hung until the hard limit). The command is dead at that point: stop it at once.
_FATAL_LINE = re.compile(r"^\s*RuntimeError: Connection was lost\.?\s*$")
CONNECTION_LOST = "Connection was lost."


def _killpg(p: subprocess.Popen) -> None:
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            p.kill()
        except OSError:
            pass


def _pump_lines(stream, sink, fatal: threading.Event | None, p: subprocess.Popen) -> None:
    try:
        for line in stream:
            sink(line)
            if fatal is not None and _FATAL_LINE.match(line):
                fatal.set()
                _killpg(p)
    except (ValueError, OSError):  # pipe closed under us while stopping
        pass


def run_cli(argv: list[str], *, cwd: Path | None = None, timeout: float | None = None,
            check: bool = True, env: dict | None = None, scrub_output: bool = True, stop_on_lost_connection: bool = False) -> CliResult:
    """Run an official CLI. Output is scrubbed before anyone sees it, unless the caller must parse it
    (`scrub_output=False`); error messages are always scrubbed. A CLI that reports a lost connection is stopped at once."""
    try:
        p = subprocess.Popen(argv, cwd=cwd, env=cli_env(env), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             errors="replace", start_new_session=True)  # own process group: a timeout kills the CLI's children too
    except FileNotFoundError as e:
        raise RemoteError(f"cannot run {argv[0]!r}: {e}. Install uv first (see references/setup.md)") from e
    outs: list[str] = []
    errs: list[str] = []
    fatal = threading.Event()
    watch = fatal if stop_on_lost_connection else None  # only the colab CLI hangs after this message
    pumps = [threading.Thread(target=_pump_lines, args=(p.stdout, outs.append, watch, p), daemon=True),
             threading.Thread(target=_pump_lines, args=(p.stderr, errs.append, watch, p), daemon=True)]
    for t in pumps:
        t.start()
    try:
        try:
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired as e:
            _killpg(p)
            raise RemoteError(f"command timed out after {timeout}s: {scrub(' '.join(argv[-4:]))}") from e
        except BaseException:
            _killpg(p)
            raise
    finally:
        for t in pumps:
            t.join(timeout=5)
        for f in (p.stdout, p.stderr):
            try:
                f.close()  # type: ignore[union-attr]
            except OSError:
                pass
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover
            pass
    out, err = "".join(outs), "".join(errs)
    res = CliResult(argv=list(argv), returncode=p.returncode, stdout=scrub(out) if scrub_output else out,
                    stderr=scrub(err) if scrub_output else err)
    if fatal.is_set():
        if check:
            raise RemoteError(f"command failed: {scrub(' '.join(argv[-4:]))}: the CLI lost its connection ({CONNECTION_LOST})")
        return res
    if check and p.returncode != 0:
        tail = scrub((err.strip() or out.strip())[-600:])
        raise RemoteError(f"command failed (exit {p.returncode}): {scrub(' '.join(argv[-4:]))}\n{tail}")
    return res


def _popen_stream(argv: list[str], cwd, env, separate_stderr: bool = False) -> subprocess.Popen:
    try:
        return subprocess.Popen(argv, cwd=cwd, env=cli_env(env), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE if separate_stderr else subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", bufsize=1, start_new_session=True)
    except FileNotFoundError as e:
        raise RemoteError(f"cannot run {argv[0]!r}: {e}. Install uv first (see references/setup.md)") from e


def _kill_tree(p: subprocess.Popen) -> None:
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:  # pragma: no cover
        pass


def _emit(line: str, out, transform) -> None:
    text = transform(line) if transform else line
    if text:
        out.write(scrub(text))
        out.flush()  # every line is visible immediately, also when our output is piped


def stream_cli(argv: list[str], *, cwd: Path | None = None, out=None, env: dict | None = None, transform=None,
               timeout: float | None = None, errors: list | None = None, stop_on_lost_connection: bool = False) -> int:
    """Run a CLI and print its output line by line as it arrives. `transform(line)` may reshape a line first;
    the result is always scrubbed before printing. With `timeout` the whole process group is killed. With an `errors`
    list, stderr is kept out of the stream and collected there (scrubbed). A reported lost connection stops the CLI at
    once (non-zero exit). Returns the exit code."""
    out = out if out is not None else sys.stdout
    p = _popen_stream(argv, cwd, env, separate_stderr=errors is not None)
    expired, fatal = threading.Event(), threading.Event()
    timer = None
    if timeout:
        timer = threading.Timer(timeout, lambda: (expired.set(), _kill_tree(p)))
        timer.start()
    err_pump = None
    if errors is not None:
        err_pump = threading.Thread(target=_pump_lines, args=(p.stderr, lambda l: errors.append(scrub(l)),
                                                              fatal if stop_on_lost_connection else None, p), daemon=True)
        err_pump.start()
    try:
        for line in p.stdout:  # type: ignore[union-attr]
            if stop_on_lost_connection and _FATAL_LINE.match(line):
                fatal.set()
                _killpg(p)
                continue
            _emit(line, out, transform)
        rc = p.wait()
    except BaseException:
        _kill_tree(p)
        raise
    finally:
        if timer:
            timer.cancel()
        if err_pump:
            err_pump.join(timeout=5)
            p.stderr.close()  # type: ignore[union-attr]
        p.stdout.close()  # type: ignore[union-attr]
    if expired.is_set():
        raise RemoteError(f"command timed out after {timeout}s: {scrub(' '.join(argv[-4:]))}")
    if fatal.is_set() and rc == 0:  # pragma: no cover
        rc = 1
    return rc


class LogFollower:
    """A long-running log command in the background, printing each line as it arrives.

    `skip` drops that many leading lines, so a restarted stream (which replays from the start) repeats nothing.
    Only stdout counts as log lines: the CLI's own warnings (stderr, e.g. a reconnect notice) go to our stderr."""

    def __init__(self, argv: list[str], *, out=None, transform=None, skip: int = 0, env: dict | None = None):
        self.out = out if out is not None else sys.stdout
        self.transform, self.skip, self.count = transform, skip, 0
        self.p = _popen_stream(argv, None, env, separate_stderr=True)
        self.thread = threading.Thread(target=self._pump, daemon=True)
        self.err_thread = threading.Thread(target=self._pump_err, daemon=True)
        self.thread.start()
        self.err_thread.start()

    def _pump(self) -> None:
        try:
            for line in self.p.stdout:  # type: ignore[union-attr]
                self.count += 1
                if self.count > self.skip:
                    _emit(line, self.out, self.transform)
        except (ValueError, OSError):  # pipe closed under us while stopping
            pass
        finally:
            try:
                self.p.stdout.close()  # type: ignore[union-attr]
            except OSError:
                pass

    def _pump_err(self) -> None:
        try:
            for line in self.p.stderr:  # type: ignore[union-attr]
                sys.stderr.write(scrub(line))
        except (ValueError, OSError):
            pass
        finally:
            try:
                self.p.stderr.close()  # type: ignore[union-attr]
            except OSError:
                pass

    def running(self) -> bool:
        return self.p.poll() is None

    def drained_count(self) -> int:
        """Lines read so far, after letting the reader finish what the (ended) command already wrote."""
        if not self.running():
            self.thread.join(timeout=5)
        return self.count

    def stop(self, grace: float = 10) -> bool:
        """Let the stream finish for `grace` seconds, then kill it (and anything it started).
        True if it ended by itself with success (the log is complete), False if it failed or had to be killed."""
        ended = True
        try:
            ended = self.p.wait(timeout=grace) == 0  # a stream that failed is not a complete log
        except subprocess.TimeoutExpired:
            ended = False
            _kill_tree(self.p)
        self.thread.join(timeout=2)
        if self.thread.is_alive():
            _kill_tree(self.p)
            self.thread.join(timeout=3)
        self.err_thread.join(timeout=2)
        return ended


def git_info(project: Path) -> dict | None:
    """{'commit': sha|None, 'dirty': bool} if project is in a git work tree, else None. Our own .cloud-runs/ is ignored."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=project, capture_output=True, text=True)
    try:
        if git("rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
            return None
        head = git("rev-parse", "HEAD")
        status = git("status", "--porcelain", "--", ".", ":(exclude).cloud-runs")
    except (FileNotFoundError, OSError):
        return None
    return {"commit": head.stdout.strip() if head.returncode == 0 else None, "dirty": bool(status.stdout.strip())}


# ---------------------------------------------------------------- staging

@dataclass(frozen=True)
class BundleFile:
    rel: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Bundle:
    kind: str
    files: tuple[BundleFile, ...]
    digest: str
    total_bytes: int
    tar_path: Path


def _glob_regex(pattern: str) -> re.Pattern:
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def _is_excluded(rel: str, regexes: list[re.Pattern]) -> bool:
    parts = rel.split("/")
    prefixes = ["/".join(parts[: i + 1]) for i in range(len(parts))]
    return any(rx.match(pre) for rx in regexes for pre in prefixes)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _check_pattern(pattern: str) -> None:
    if pattern.startswith("/") or ".." in PurePosixPath(pattern).parts:
        raise RefusedError(f"refusing pattern {pattern!r}: it must stay inside the project")


# Never shipped, whatever the include patterns say: secrets, private folders, environments, our own working dirs.
BUILTIN_EXCLUDES = (
    "**/.git", "**/.cloud-runs", "**/.kaggle", "**/.ssh", "**/.aws", "**/.venv", "**/venv", "**/node_modules",
    "**/__pycache__", "**/.DS_Store", "**/.env", "**/.env.*", "**/*.pem", "**/*.key", "**/id_rsa*", "**/id_ed25519*",
    "**/*access_token*", "**/kaggle.json",
)


class _HashingReader:
    """File wrapper that hashes what tarfile reads from it."""

    def __init__(self, f):
        self.f, self.h = f, hashlib.sha256()

    def read(self, n=-1):
        block = self.f.read(n)
        self.h.update(block)
        return block

    def hexdigest(self) -> str:
        return self.h.hexdigest()


def stage_bundle(project: Path, kind: str, files: FileSet, out_dir: Path,
                 extra: dict[str, Path] | None = None) -> Bundle:
    """Select files, write a deterministic out_dir/bundle.tar and a digest-named marker file.

    File selection walks the tree itself and matches our own glob rules, so it is identical on every Python version.
    """
    if kind not in ("code", "data"):
        raise ValueError(f"unknown bundle kind {kind!r}")
    root = Path(project).resolve()
    excludes = [_glob_regex(p) for p in (*files.exclude, *BUILTIN_EXCLUDES)]
    includes = []
    for pattern in files.include:
        _check_pattern(pattern)
        includes.append((pattern, _glob_regex(pattern)))

    matched: dict[str, list[str]] = {pattern: [] for pattern, _ in includes}
    candidates: dict[str, Path] = {}
    if includes:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            rel_dir = Path(dirpath).relative_to(root).as_posix()
            rel_dir = "" if rel_dir == "." else rel_dir
            dirnames[:] = sorted(d for d in dirnames if not _is_excluded(f"{rel_dir}/{d}".lstrip("/"), excludes))
            for name in sorted(filenames):
                rel = f"{rel_dir}/{name}".lstrip("/")
                for pattern, rx in includes:
                    if rx.match(rel):
                        matched[pattern].append(rel)
                        candidates[rel] = Path(dirpath) / name
    chosen: dict[str, Path] = {}
    for pattern, _ in includes:
        if not matched[pattern]:
            raise RefusedError(f"include pattern {pattern!r} matched no files in {root} "
                               "(files under .git, .venv, secrets such as .env or *.pem, and your exclude patterns are never shipped)")
        for rel in matched[pattern]:
            target = candidates[rel].resolve()
            if not target.is_relative_to(root):
                raise RefusedError(f"refusing {rel}: it is a link that points outside the project")
            if _is_excluded(rel, excludes):
                continue
            if target != candidates[rel].absolute() and _is_excluded(target.relative_to(root).as_posix(), excludes):
                raise RefusedError(f"refusing {rel}: it is a link to {target.relative_to(root).as_posix()}, which is never shipped "
                                   "(secret-looking files and your exclude patterns apply to what a link points at)")
            chosen[rel] = candidates[rel]
    for rel, src in (extra or {}).items():
        _check_pattern(rel)
        chosen[rel] = Path(src)

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    marker_prefix = f"CLOUD_RUNS_{kind.upper()}."
    for old in out_dir.glob(marker_prefix + "*.json"):
        old.unlink()
    tar_path = out_dir / "bundle.tar"
    tmp_tar = out_dir / "bundle.tar.tmp"
    # Each file is read once: the hash recorded (and approved) is of exactly the bytes written into the archive.
    entries = []
    with tarfile.open(tmp_tar, "w", format=tarfile.GNU_FORMAT) as tar:
        for rel in sorted(chosen):
            src = chosen[rel]
            size = src.stat().st_size
            info = tarfile.TarInfo(rel)
            info.size, info.mtime, info.mode, info.uid, info.gid = size, 0, 0o644, 0, 0
            info.uname = info.gname = ""
            with open(src, "rb") as f:
                reader = _HashingReader(f)
                try:
                    tar.addfile(info, reader)
                except OSError as e:  # tarfile: "unexpected end of data"
                    raise RefusedError(f"{rel} changed while it was being packed; run the command again") from e
            entries.append((rel, src, size, reader.hexdigest()))
    os.replace(tmp_tar, tar_path)
    digest = hashlib.sha256("".join(f"{rel}\0{sha}\n" for rel, _, _, sha in entries).encode()).hexdigest()
    total = sum(e[2] for e in entries)
    marker = out_dir / f"{marker_prefix}{digest[:12]}.json"
    marker.write_text(json.dumps({"schema": 2, "kind": kind, "digest": digest, "files": [
        {"rel": r, "size": sz, "sha256": sh} for r, _, sz, sh in entries], "total_bytes": total,
        "tar_sha256": _sha256_file(tar_path)}, indent=1))
    return Bundle(kind=kind, files=tuple(BundleFile(r, s_, h) for r, _, s_, h in entries),
                  digest=digest, total_bytes=total, tar_path=tar_path)


# ---------------------------------------------------------------- plan and approval

def plan_digest(plan: dict) -> str:
    # quota changes by the minute; data_upload flips from "required" to "unchanged" once an upload landed.
    # The data's content is covered by data_digest.
    body = {k: v for k, v in plan.items() if k not in ("quota", "data_upload")}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def build_plan(cfg: Config, platform: str, name: str, attempt: int, args: tuple[str, ...],
               code: Bundle, data: Bundle, data_remote_digest: str | None, quota: dict | None) -> dict:
    section = {"kaggle": cfg.kaggle, "colab": cfg.colab}.get(platform)
    if section is None:
        raise ConfigError(f"compute.toml has no [{platform}] section (or unknown platform {platform!r})")
    if cfg.run.entrypoint not in {f.rel for f in code.files}:
        raise RefusedError(f"entrypoint {cfg.run.entrypoint!r} is not in the code bundle; add it to [code].include")
    req_digest = None
    if cfg.run.requirements:
        req = Path(cfg.project) / cfg.run.requirements
        if not req.is_file():
            raise ConfigError(f"requirements file not found: {cfg.run.requirements}")
        if cfg.run.requirements not in {f.rel for f in code.files}:
            raise RefusedError(f"requirements file {cfg.run.requirements!r} is not in the code bundle; add it to [code].include "
                               "or the remote install would fail after quota is spent")
        req_digest = _sha256_file(req)
    if not data.files:
        data_upload = "none"
    elif data_remote_digest == data.digest[:12]:
        data_upload = "unchanged"
    else:
        data_upload = "required"
    slugs = None
    if platform == "kaggle":
        slugs = {"code": f"{section.dataset_prefix}-code", "data": f"{section.dataset_prefix}-data"}
    return {
        "schema": 1,
        "platform": platform,
        "run_id": make_run_id(name, attempt, code.digest),
        "name": name,
        "attempt": attempt,
        "entrypoint": cfg.run.entrypoint,
        "args": list(args),
        "accelerator": section.accelerator,
        "timeout_h": section.timeout_h if platform == "kaggle" else None,
        "internet": section.internet if platform == "kaggle" else None,
        "allow_cpu_fallback": cfg.run.allow_cpu_fallback,
        "code_digest": code.digest,
        "data_digest": data.digest,
        "data_upload": data_upload,
        "requirements_digest": req_digest,
        "visibility": "private",
        "dataset_slugs": slugs,
        "files": {
            "code": [{"rel": f.rel, "size": f.size, "sha256": f.sha256} for f in code.files],
            "data": [{"rel": f.rel, "size": f.size, "sha256": f.sha256} for f in data.files],
        },
        "quota": quota,
    }


def check_approval(plan: dict, approve: str | None, approve_data: str | None) -> None:
    """Refuse unless the caller holds the digest of exactly this plan (and, if data must be uploaded, its digest)."""
    if not approve:
        raise RefusedError("no approval given: run `plan`, show it to the owner, then `submit --approve <plan digest>`")
    if approve != plan_digest(plan):
        raise RefusedError("approval does not match the current plan (files, args or hardware changed since `plan`); run `plan` again")
    if plan["data_upload"] == "required" and approve_data != plan["data_digest"]:
        raise RefusedError("the data dataset must be uploaded or changed: confirm separately with --approve-data <data digest>")


# ---------------------------------------------------------------- chunked transfer

DEFAULT_CHUNK_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True)
class ChunkInfo:
    index: int
    size: int
    sha256: str


def split_manifest(path: Path, chunk_bytes: int = DEFAULT_CHUNK_BYTES) -> list[ChunkInfo]:
    """Describe a file as fixed-size chunks (index, size, sha256). Reads one chunk at a time."""
    out = []
    with open(path, "rb") as f:
        index = 0
        while True:
            block = f.read(chunk_bytes)
            if not block:
                break
            out.append(ChunkInfo(index, len(block), hashlib.sha256(block).hexdigest()))
            index += 1
    return out


def read_chunk(path: Path, index: int, chunk_bytes: int = DEFAULT_CHUNK_BYTES) -> bytes:
    with open(path, "rb") as f:
        f.seek(index * chunk_bytes)
        return f.read(chunk_bytes)


def join_chunks(dest: Path, manifest: list[ChunkInfo], fetch, expected_sha256: str | None = None) -> str:
    """Fetch chunks one at a time, verify each, and assemble `dest` atomically. Returns whole-file sha256.

    Memory stays at one chunk: each chunk is written to `<dest>.part` before the next is fetched.
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    whole = hashlib.sha256()
    try:
        with open(part, "wb") as out:
            for info in manifest:
                block = fetch(info)
                if len(block) != info.size:
                    raise VerifyError(f"chunk {info.index} of {dest.name}: expected {info.size} bytes, got {len(block)}")
                if hashlib.sha256(block).hexdigest() != info.sha256:
                    raise VerifyError(f"chunk {info.index} of {dest.name}: checksum mismatch")
                out.write(block)
                out.flush()  # the chunk is on disk before the next one is fetched
                whole.update(block)
        digest = whole.hexdigest()
        if expected_sha256 is not None and digest != expected_sha256:
            raise VerifyError(f"{dest.name}: whole-file checksum mismatch")
        os.replace(part, dest)
        return digest
    except BaseException:
        part.unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------- receipts

def run_dir(project: Path, run_id: str) -> Path:
    if not run_id or run_id in (".", "..") or "/" in run_id or "\\" in run_id:
        raise ConfigError(f"invalid run id {run_id!r}")
    return Path(project) / ".cloud-runs" / "runs" / run_id


@contextlib.contextmanager
def _receipt_lock(d: Path):
    """Serialise read-modify-write of one receipt between processes (watch, status and submit may run at once)."""
    import fcntl
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "receipt.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _write_receipt_file(d: Path, data: dict) -> Path:
    import tempfile
    text = json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False)
    if scrub(text) != text:
        raise RefusedError("refusing to write a receipt that contains a credential-looking value")
    final = d / "receipt.json"
    fd, tmp = tempfile.mkstemp(dir=d, prefix="receipt.", suffix=".tmp")  # unique: concurrent writers never share it
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, final)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return final


def write_receipt(project: Path, run_id: str, data: dict) -> Path:
    d = run_dir(project, run_id)
    d.mkdir(parents=True, exist_ok=True)
    with _receipt_lock(d):
        return _write_receipt_file(d, data)


def read_receipt(project: Path, run_id: str) -> dict:
    f = run_dir(project, run_id) / "receipt.json"
    if not f.is_file():
        raise ConfigError(f"no receipt for run {run_id} under {Path(project) / '.cloud-runs' / 'runs'}")
    return json.loads(f.read_text(encoding="utf-8"))


def update_receipt(project: Path, run_id: str, **fields) -> dict:
    d = run_dir(project, run_id)
    with _receipt_lock(d):
        data = read_receipt(project, run_id)
        data.update(fields)
        _write_receipt_file(d, data)
    return data


def list_receipts(project: Path) -> list[dict]:
    """All local run receipts, newest first. Unreadable receipts are skipped."""
    runs = Path(project) / ".cloud-runs" / "runs"
    out = []
    if runs.is_dir():
        for d in runs.iterdir():
            f = d / "receipt.json"
            try:
                out.append(json.loads(f.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
    return sorted(out, key=lambda r: r.get("start_time") or "", reverse=True)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@contextlib.contextmanager
def submit_lock(project: Path, run_id: str):
    """One submit per run at a time. A lock left by a dead process is taken over."""
    d = run_dir(project, run_id)
    d.mkdir(parents=True, exist_ok=True)
    path = d / "submit.lock"
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                pid = int(path.read_text().strip())
            except (ValueError, OSError):
                pid = None
            if pid and _pid_alive(pid):
                raise RefusedError(f"another submit for run {run_id} is in progress (process {pid}); "
                                   f"if that is wrong, delete {path}")
            path.unlink(missing_ok=True)  # stale lock
            continue
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        break
    else:
        raise RefusedError(f"could not take the submit lock for run {run_id}: {path}")
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def next_attempt(project: Path, name: str) -> int:
    runs = Path(project) / ".cloud-runs" / "runs"
    pat = re.compile(rf"^{re.escape(name)}-a(\d+)-")
    best = 0
    if runs.is_dir():
        for d in runs.iterdir():
            m = pat.match(d.name)
            if m:
                best = max(best, int(m.group(1)))
    return best + 1


# ---------------------------------------------------------------- keepalive (watch must not be killed)

def in_tmux(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return bool(env.get("TMUX") or env.get("STY"))


def keepalive_prefix(system: str, in_tmux_: bool, have) -> list[str]:
    """Command prefix that keeps this machine awake while `watch` runs (macOS only)."""
    if system == "Darwin" and have("caffeinate"):
        return ["caffeinate", "-i"]
    return []


def keepalive_warning(system: str, in_tmux_: bool, have) -> str | None:
    if system == "Darwin":
        return None if have("caffeinate") else "caffeinate not found: macOS may sleep and stop `watch`."
    if not in_tmux_:
        return ("not inside tmux or screen: an SSH drop would kill `watch`. "
                "Run it in tmux, e.g. `tmux new -s runs`, then start `watch` there.")
    return None


def maybe_reexec_with_keepalive(argv: list[str], system: str, in_tmux_: bool, have, execvp, environ) -> None:
    """On macOS re-run this command once under `caffeinate -i`. No-op elsewhere or if already done."""
    if environ.get("CLOUD_RUNS_KEEPALIVE") == "1":
        return
    prefix = keepalive_prefix(system, in_tmux_, have)
    if not prefix:
        return
    environ["CLOUD_RUNS_KEEPALIVE"] = "1"
    execvp(prefix[0], [*prefix, sys.executable, *argv])


# ---------------------------------------------------------------- safe local extraction

def collect_workdir(project: Path, run_id: str) -> Path:
    """A fresh folder next to the receipt where a download is verified before anything reaches the destination."""
    import tempfile
    d = run_dir(project, run_id)
    d.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="collect-", dir=d))


def keep_failed(work: Path, project: Path, run_id: str) -> Path:
    """Set a download that failed verification aside (never into the destination) and return where it went."""
    from datetime import datetime, timezone
    import shutil
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    target = run_dir(project, run_id) / f"failed-collect-{stamp}"
    n = 1
    while target.exists():
        n += 1
        target = run_dir(project, run_id) / f"failed-collect-{stamp}-{n}"
    shutil.move(str(work), str(target))
    return target


def publish_verified(work: Path, dest: Path) -> list[str]:
    """Move verified files from `work` into `dest`, replacing same-named files only. Nothing else in dest is touched."""
    import shutil
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    files = sorted(p for p in Path(work).rglob("*") if p.is_file() or p.is_symlink())
    rels = []
    for src in files:
        rel = src.relative_to(work).as_posix()
        target = (root / rel).resolve()
        if src.is_symlink() or not target.is_relative_to(root):
            raise VerifyError(f"refusing to publish {rel!r}: it is a link or points outside {dest}")
        rels.append((rel, src, target))
    for rel, src, target in rels:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(target))
    return [r for r, _, _ in rels]


def extract_tar_safely(tar_path: Path, dest: Path) -> list[str]:
    """Extract a tar into dest. Validates every member first; never deletes anything in dest.

    Returns the relative paths of the regular files written.
    """
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    written: list[str] = []
    with tarfile.open(tar_path) as tar:
        members = []
        for m in tar.getmembers():
            name = m.name[2:] if m.name.startswith("./") else m.name
            if name in ("", "."):
                continue
            target = (root / name).resolve()
            if name.startswith("/") or ".." in PurePosixPath(name).parts or not target.is_relative_to(root):
                raise VerifyError(f"unsafe path in downloaded archive: {m.name!r}")
            if m.issym() or m.islnk() or m.isdev() or m.isfifo():
                raise VerifyError(f"unsupported entry in downloaded archive: {m.name!r}")
            members.append((m, name, target))
        for m, name, target in members:
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tar.extractfile(m)
            with open(target, "wb") as out:
                while True:
                    block = src.read(1024 * 1024)
                    if not block:
                        break
                    out.write(block)
            written.append(name)
    return written


# ---------------------------------------------------------------- registry fields (experiment-log columns)

def registry_fields(runner_status: dict | None, outputs: list[dict]) -> dict:
    """hardware_id, environment_hash, checkpoint_hash, gpu_hours for a finished run. Missing inputs give None.

    gpu_hours is the wall-clock duration of the run on the machine (Kaggle's quota counts session time).
    checkpoint_hash ignores any folder prefix before `checkpoints/`, so a run hashes the same on Kaggle and Colab.
    """
    env = (runner_status or {}).get("env") or {}
    gpus = env.get("gpus") or []
    counts: dict[str, int] = {}
    for g in gpus:
        counts[g] = counts.get(g, 0) + 1
    hardware_id = ", ".join(f"{n}x {name}" for name, n in sorted(counts.items())) or None
    tpu = ((runner_status or {}).get("hardware") or {}).get("tpu") or {}
    if hardware_id is None and tpu.get("detected"):  # e.g. real Colab: "TPU v5e-1 (1x TPU v5 lite)"
        jax = (tpu.get("frameworks") or {}).get("jax") or {}
        kind = (tpu.get("env") or {}).get("TPU_ACCELERATOR_TYPE")
        hardware_id = f"TPU {kind or 'detected'}" + (f" ({jax['count']}x {jax.get('kind') or 'device'})" if jax.get("count") else "")

    environment_hash = None
    if env:
        keys = {k: env.get(k) for k in ("python", "torch", "cuda", "packages_digest")}
        environment_hash = hashlib.sha256(json.dumps(keys, sort_keys=True).encode()).hexdigest()

    lines = []
    for o in sorted(outputs, key=lambda o: o["name"]):
        m = re.search(r"(?:^|/)(checkpoints/.*)$", o["name"])
        if m:
            lines.append(f"{m.group(1)}\0{o['sha256']}\n")
    checkpoint_hash = hashlib.sha256("".join(sorted(lines)).encode()).hexdigest() if lines else None

    gpu_hours = None
    started, ended = (runner_status or {}).get("started"), (runner_status or {}).get("ended")
    if isinstance(started, (int, float)) and isinstance(ended, (int, float)) and ended >= started:
        gpu_hours = round((ended - started) / 3600, 4)
    return {"hardware_id": hardware_id, "environment_hash": environment_hash,
            "checkpoint_hash": checkpoint_hash, "gpu_hours": gpu_hours}


def format_hardware(hw: dict | None) -> str:
    """Readable one-liner of the recorded hardware (single implementation lives in remote_runner.py)."""
    from remote_runner import format_hardware as _fmt
    return _fmt(hw)
