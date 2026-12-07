"""cloud-runs remote runner. Runs ON Kaggle or Colab, never on the local machine.

Shipped inside the code bundle (as .cloud_runs/remote_runner.py). Stdlib only, Python >= 3.8 syntax-safe.
It finds the mounted bundles by marker files, extracts them, sets INPUT_DIR / OUT_DIR, runs the
project's entrypoint and writes OUT_DIR/runner_status.json. A run with no run_summary.json is a failure.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import time
import traceback
from pathlib import Path

MAX_MARKER_DEPTH = 4
KEY_PACKAGES = ("torch", "transformers", "sentence-transformers", "peft", "accelerate", "numpy", "datasets")


def find_marker(root: Path, kind: str, digest: str | None = None) -> Path | None:
    """Directory holding CLOUD_RUNS_<KIND>.<digest12>.json, searched a few levels below root.

    With `digest` only the marker of exactly that content version counts: a dataset that was replaced by a newer
    upload after this run was queued is never picked up silently.
    """
    root = Path(root)
    if not root.is_dir():
        return None
    prefix = f"CLOUD_RUNS_{kind.upper()}."
    want = f"{prefix}{digest[:12]}.json" if digest else None
    base_depth = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root):
        if len(Path(dirpath).parts) - base_depth >= MAX_MARKER_DEPTH:
            dirnames[:] = []
        for name in sorted(filenames):
            if name.startswith(prefix) and name.endswith(".json") and (want is None or name == want):
                return Path(dirpath)
    return None


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _safe_extract(tar_path: Path, dest: Path) -> None:
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    root = dest.resolve()
    with tarfile.open(tar_path) as tar:
        for m in tar.getmembers():
            target = (root / m.name).resolve()
            if m.name.startswith("/") or not target.is_relative_to(root) or m.issym() or m.islnk() or m.isdev():
                raise ValueError(f"unsafe path in bundle: {m.name!r}")
        if hasattr(tarfile, "data_filter"):
            tar.extractall(root, filter="data")
        else:  # pragma: no cover - old Python
            tar.extractall(root)


def _copy_unpacked(src_dir: Path, marker: dict, dest: Path, kind: str) -> None:
    """The platform unpacked our archive: verify every file against the marker's manifest, then copy it."""
    files = marker.get("files")
    if not files:
        raise ValueError(f"{kind} dataset has no bundle.tar and its marker lists no files")
    base = next((b for b in (src_dir, src_dir / "bundle") if (b / files[0]["rel"]).is_file()), None)
    if base is None:
        raise ValueError(f"{kind} dataset: neither bundle.tar nor the unpacked files were found in {src_dir}")
    if Path(dest).exists():
        shutil.rmtree(dest)
    Path(dest).mkdir(parents=True)
    root = Path(dest).resolve()
    for f in files:
        rel = f["rel"]
        target = (root / rel).resolve()
        if rel.startswith("/") or not target.is_relative_to(root):
            raise ValueError(f"unsafe path in manifest: {rel!r}")
        src = base / rel
        if not src.is_file():
            raise ValueError(f"{kind} dataset is missing {rel}")
        if _sha256_file(src) != f["sha256"]:
            raise ValueError(f"{kind} dataset: {rel} does not match its checksum")
        target.parent.mkdir(parents=True, exist_ok=True)
        if kind == "data":
            # data can be gigabytes and is read-only input: link it (already verified above) instead of duplicating it
            try:
                os.symlink(src.resolve(), target)
                continue
            except OSError:
                pass
        shutil.copyfile(src, target)


def _mount(cfg: dict, kind: str, dest: Path, required: bool) -> str | None:
    """Verify and extract one bundle. Returns "tar" or "unpacked" (how the platform delivered it), None if absent."""
    expected = cfg.get(f"{kind}_digest")
    d = find_marker(Path(cfg["input_root"]), kind, expected)
    if d is None:
        if expected:
            other = find_marker(Path(cfg["input_root"]), kind)
            if other is not None:
                found = sorted(p.name for p in other.glob(f"CLOUD_RUNS_{kind.upper()}.*.json"))[0].split(".")[1]
                raise ValueError(f"{kind} dataset version mismatch: mounted {found}, expected {expected[:12]}; "
                                 "the dataset was replaced after this run was queued")
        if required:
            raise FileNotFoundError(f"{kind} dataset marker not found under {cfg['input_root']}")
        return None
    marker_files = sorted(d.glob(f"CLOUD_RUNS_{kind.upper()}.*.json"))
    want = f"CLOUD_RUNS_{kind.upper()}.{expected[:12]}.json" if expected else None
    marker_path = next((m for m in marker_files if want is None or m.name == want), marker_files[0])
    marker = json.loads(marker_path.read_text())
    if expected and marker.get("digest") != expected:
        raise ValueError(f"{kind} dataset marker digest does not match the approved version")
    tar = d / "bundle.tar"
    if tar.is_file():
        if marker.get("tar_sha256") and _sha256_file(tar) != marker["tar_sha256"]:
            raise ValueError(f"{kind} bundle checksum mismatch (the uploaded archive is not the one that was staged)")
        _safe_extract(tar, dest)
        return "tar"
    _copy_unpacked(d, marker, dest, kind)
    return "unpacked"


def prepare_inputs(cfg: dict, modes: dict | None = None) -> Path:
    """Verify and extract the code (required) and data (optional) bundles into <input_dir>/code and /data.

    `modes`, if given, is filled with how each bundle arrived ("tar" or "unpacked")."""
    modes = modes if modes is not None else {}
    input_dir = Path(cfg["input_dir"])
    input_dir.mkdir(parents=True, exist_ok=True)
    modes["code"] = _mount(cfg, "code", input_dir / "code", required=True)
    data_mode = _mount(cfg, "data", input_dir / "data", required=bool(cfg.get("data_digest")))
    if data_mode:
        modes["data"] = data_mode
    else:
        shutil.rmtree(input_dir / "data", ignore_errors=True)
    return input_dir


TORCH_PROBE = """import json
out = {"torch": None, "cuda": None, "gpus": []}
try:
    import torch
    out["torch"] = torch.__version__
    out["cuda"] = torch.version.cuda
    if torch.cuda.is_available():
        out["gpus"] = [torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())]
except Exception:
    pass
print(json.dumps(out))
"""

JAX_PROBE = """import json
out = {}
try:
    import jax
    d = jax.devices()
    out["jax"] = {"platform": d[0].platform, "count": len(d), "kind": getattr(d[0], "device_kind", None)}
except Exception as e:
    out["jax"] = {"error": repr(e)[:200]}
print(json.dumps(out))
"""

XLA_PROBE = """import json
out = {}
try:
    import torch_xla.core.xla_model as xm
    devs = xm.get_xla_supported_devices()
    out["torch_xla"] = {"count": len(devs), "devices": [str(d) for d in devs][:16]}
except Exception as e:
    out["torch_xla"] = {"error": repr(e)[:200]}
print(json.dumps(out))
"""

TPU_ENV = ("TPU_ACCELERATOR_TYPE", "TPU_NAME", "TPU_WORKER_ID", "COLAB_TPU_ADDR", "PJRT_DEVICE")


def _probe(code: str, timeout: float = 60) -> dict | None:
    """Run framework code in a short-lived subprocess. Importing torch/jax in this long-lived process would pin GPU
    memory (and can lock a TPU) for the whole run; a subprocess releases everything when it exits."""
    try:
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if r.returncode != 0:
        return None
    for line in reversed(r.stdout.splitlines()):
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def collect_env() -> dict:
    """Versions only. Never the process environment (it can hold secrets)."""
    info: dict = {"python": sys.version.split()[0], "platform": platform.platform(), "machine": platform.machine()}
    try:
        from importlib import metadata
        dists = sorted((d.metadata["Name"] or "", d.version) for d in metadata.distributions())
        info["packages_digest"] = hashlib.sha256(json.dumps(dists).encode()).hexdigest()
        have = {n.lower().replace("_", "-"): v for n, v in dists}
        info["packages"] = {k: have[k] for k in KEY_PACKAGES if k in have}
    except Exception as e:  # pragma: no cover
        info["packages_digest"] = f"unavailable: {e}"
        info["packages"] = {}
    torch = _probe(TORCH_PROBE) or {}
    info["torch"] = torch.get("torch")
    info["cuda"] = torch.get("cuda")
    info["gpus"] = torch.get("gpus") or []
    return info


def _nvidia_smi_rows(fields: str) -> list[list[str]] | None:
    if not shutil.which("nvidia-smi"):
        return None
    try:
        r = subprocess.run(["nvidia-smi", f"--query-gpu={fields}", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=20)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if r.returncode != 0:
        return None
    return [[c.strip() for c in line.split(",")] for line in r.stdout.splitlines() if line.strip()]


def _gpus() -> list[dict]:
    rows = _nvidia_smi_rows("index,name,memory.total,driver_version,compute_cap")
    with_cap = rows is not None
    if rows is None:  # older drivers reject compute_cap
        rows = _nvidia_smi_rows("index,name,memory.total,driver_version")
    out = []
    for row in rows or []:
        if len(row) < 4:
            continue
        try:
            out.append({"index": int(row[0]), "name": row[1], "memory_total_mb": int(float(row[2])), "driver_version": row[3],
                        "compute_cap": row[4] if with_cap and len(row) > 4 else None})
        except ValueError:
            continue
    return out


def _gb(n_bytes: float) -> float:
    return round(n_bytes / 1e9, 2)


def _memory() -> dict:
    total = avail = None
    try:
        info = {l.split(":")[0]: int(l.split()[1]) * 1024 for l in open("/proc/meminfo") if ":" in l and len(l.split()) > 1}
        total, avail = info.get("MemTotal"), info.get("MemAvailable")
    except OSError:
        pass
    if total is None and platform.system() == "Darwin":
        try:
            total = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=5).stdout.strip())
        except (ValueError, OSError, subprocess.TimeoutExpired):
            pass
    limit = None
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            raw = open(path).read().strip()
            if raw.isdigit() and (total is None or int(raw) < total):
                limit = int(raw)
                break
        except OSError:
            continue
    return {"total_gb": _gb(total) if total else None, "available_gb": _gb(avail) if avail else None,
            "cgroup_limit_gb": _gb(limit) if limit else None}


def _cpu() -> dict:
    model = None
    try:
        for line in open("/proc/cpuinfo"):
            if line.lower().startswith("model name"):
                model = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    return {"count": os.cpu_count() or 1, "model": model or platform.processor() or platform.machine()}


def _disk(paths: list[str]) -> dict:
    out = {}
    for p in paths:
        probe = Path(p)
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        try:
            u = shutil.disk_usage(probe)
            out[p] = {"total_gb": _gb(u.total), "free_gb": _gb(u.free)}
        except OSError:
            continue
    return out


def _tpu(probe_frameworks: bool, accel_glob: str) -> dict:
    env = {k: os.environ[k] for k in TPU_ENV if k in os.environ}
    devices = sorted(glob.glob(accel_glob))
    detected = bool(devices) or any(k in env for k in ("TPU_ACCELERATOR_TYPE", "TPU_NAME", "COLAB_TPU_ADDR")) \
        or env.get("PJRT_DEVICE", "").upper() == "TPU"
    frameworks: dict = {}
    if probe_frameworks and detected:
        for module, code in (("jax", JAX_PROBE), ("torch_xla", XLA_PROBE)):
            if importlib.util.find_spec(module):
                frameworks.update(_probe(code, 90) or {})
    return {"detected": detected, "env": env, "devices": devices, "frameworks": frameworks}


def collect_hardware(probe_frameworks: bool = True, accel_glob: str = "/dev/accel*", disk_paths: list[str] | None = None) -> dict:
    """Which GPUs (name, memory, driver), which TPU, CPU, RAM (and container limit), free disk. No environment values."""
    import tempfile
    return {"cpu": _cpu(), "memory": _memory(), "disk": _disk(disk_paths or [tempfile.gettempdir()]),
            "gpus": _gpus(), "tpu": _tpu(probe_frameworks, accel_glob)}


def hardware_mismatch(expect: dict | None, hw: dict | None) -> str | None:
    """Why the machine does not match the requested accelerator, or None. A run must never silently fall back to CPU."""
    expect = expect or {}
    if not expect or not hw:
        return None
    if expect.get("tpu"):
        tpu = hw.get("tpu") or {}
        on_tpu = tpu.get("detected") or any(isinstance(f, dict) and f.get("platform") == "tpu" for f in (tpu.get("frameworks") or {}).values())
        if not on_tpu:
            return "requested a TPU but the machine has no TPU"
    if expect.get("gpu") and not (hw.get("gpus") or []):
        return "requested a GPU but the machine has no GPU"
    return None


def format_hardware(hw: dict | None) -> str:
    """One readable line for logs and `collect`."""
    if not hw:
        return "hardware: unknown"
    parts = []
    gpus = hw.get("gpus") or []
    if gpus:
        names: dict[str, int] = {}
        for g in gpus:
            names[g["name"]] = names.get(g["name"], 0) + 1
        mem = sorted({g["memory_total_mb"] for g in gpus})
        mem_text = f"{mem[0]} MiB each" if len(mem) == 1 else ", ".join(f"{m} MiB" for m in mem)
        drv = sorted({g.get("driver_version") for g in gpus if g.get("driver_version")})
        parts.append(", ".join(f"{n}x {name}" for name, n in names.items()) + f" ({mem_text}" + (f", driver {drv[0]}" if drv else "") + ")")
    else:
        parts.append("no GPU")
    tpu = hw.get("tpu") or {}
    if tpu.get("detected"):
        kind = (tpu.get("env") or {}).get("TPU_ACCELERATOR_TYPE") or "detected"
        jax = (tpu.get("frameworks") or {}).get("jax") or {}
        extra = f", {jax['count']}x {jax.get('kind') or 'device'}" if jax.get("count") else (f", {len(tpu['devices'])} accel devices" if tpu.get("devices") else "")
        parts.append(f"TPU {kind}{extra}")
    else:
        parts.append("no TPU")
    cpu, mem = hw.get("cpu") or {}, hw.get("memory") or {}
    if cpu:
        parts.append(f"{cpu.get('count')} CPU" + (f" ({cpu['model']})" if cpu.get("model") else ""))
    if mem.get("total_gb"):
        text = f"{mem['total_gb']} GB RAM" + (f", {mem['available_gb']} GB free" if mem.get("available_gb") else "")
        if mem.get("cgroup_limit_gb"):
            text += f", container limit {mem['cgroup_limit_gb']} GB"
        parts.append(text)
    for path, d in (hw.get("disk") or {}).items():
        parts.append(f"disk {path}: {d['free_gb']} GB free of {d['total_gb']} GB")
    return "hardware: " + " | ".join(parts)


def _write_status(out_dir: Path, **fields) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out_dir / "runner_status.json.tmp"
    tmp.write_text(json.dumps(fields, indent=1, sort_keys=True))
    os.replace(tmp, out_dir / "runner_status.json")


def _stream(argv: list[str], cwd: Path, env: dict) -> int:
    """Forward the script's output the moment it is written. A progress bar (tqdm writes "\\r" then the bar, with no
    newline) is shown when it is drawn, not one refresh late. Invalid UTF-8 is replaced; a character is never split."""
    import codecs
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    with subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as p:
        while True:
            chunk = p.stdout.read1(65536)  # type: ignore[union-attr]
            text = decoder.decode(chunk, final=not chunk)
            if text:
                sys.stdout.write(text)
                sys.stdout.flush()
            if not chunk:
                return p.wait()


def run(cfg: dict) -> int:
    out_dir = Path(cfg["out_dir"])
    started = time.time()
    modes: dict = {}
    status: dict = {"state": "failed_setup", "returncode": None, "started": started, "ended": None, "env": None, "inputs": modes}

    def finish(state: str, rc: int, **extra) -> int:
        status.update(state=state, returncode=rc, ended=time.time(), **extra)
        _write_status(out_dir, **status)
        return rc if rc else (0 if state == "complete" else 1)

    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        input_dir = prepare_inputs(cfg, modes)
    except Exception as e:
        print(f"cloud-runs: setup failed: {e}", flush=True)
        return finish("failed_setup", 1, error=str(e), env=collect_env())

    status["env"] = collect_env()
    status["hardware"] = collect_hardware(disk_paths=[str(input_dir), str(out_dir)])
    print(f"cloud-runs: {format_hardware(status['hardware'])}", flush=True)
    mismatch = hardware_mismatch(cfg.get("expect"), status["hardware"])
    if mismatch and not cfg.get("allow_cpu_fallback"):
        print(f"cloud-runs: STOPPED before running your script: {mismatch}. Nothing was run, so no accelerator time is wasted. "
              "Set [run] allow_cpu_fallback = true in compute.toml to run on the CPU anyway.", flush=True)
        return finish("failed_hardware", 1, error=mismatch, env=status["env"])
    if mismatch:
        print(f"cloud-runs: WARNING: {mismatch}; continuing on the CPU because allow_cpu_fallback = true", flush=True)
    code_dir = input_dir / "code"
    env = dict(os.environ)
    env.update(INPUT_DIR=str(input_dir), OUT_DIR=str(out_dir), PYTHONUNBUFFERED="1")

    if cfg.get("requirements") and not cfg.get("skip_pip"):
        req = code_dir / cfg["requirements"]
        print(f"cloud-runs: pip install -r {cfg['requirements']}", flush=True)
        rc = _stream([sys.executable, "-m", "pip", "install", "-q", "-r", str(req)], code_dir, env)
        if rc != 0:
            return finish("failed_pip", rc, env=collect_env())
        status["env"] = collect_env()  # record the environment the entrypoint actually ran in (after the pinned install)

    argv = [sys.executable, cfg["entrypoint"], *cfg.get("args", [])]
    print(f"cloud-runs: running {' '.join(argv[1:])}", flush=True)
    try:
        rc = _stream(argv, code_dir, env)
    except Exception:
        traceback.print_exc()
        return finish("failed", 1, env=status["env"])
    if rc != 0:
        return finish("failed", rc, env=status["env"])
    if not (out_dir / "run_summary.json").is_file():
        print("cloud-runs: entrypoint exited 0 but wrote no run_summary.json: treating as failed", flush=True)
        return finish("failed_no_summary", 1, env=status["env"])
    return finish("complete", 0, env=status["env"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="cloud-runs remote runner")
    ap.add_argument("--config", required=True, help="path to run.json")
    ns = ap.parse_args(argv)
    lock = _single_trainer_lock(Path(ns.config).parent)
    if lock is False:
        print("cloud-runs: a trainer for this run is already running in this work folder; not starting a second one", flush=True)
        return 3
    if lock:  # durable proof that this run's trainer started (survives a lost launch reply and an empty run.pid)
        try:
            (Path(ns.config).parent / "run.started").write_text(json.dumps({"pid": os.getpid(), "started": time.time()}))
        except OSError:
            pass
    try:
        cfg = json.loads(Path(ns.config).read_text())
        return run(cfg)
    finally:
        if lock:
            _LOCKS.remove(lock)
            lock.close()  # releases the lock


_LOCKS: list = []


def _single_trainer_lock(work: Path):
    """Hold an exclusive lock on <work>/run.lock for the whole run, so a second launch of the same run exits at once.
    Returns the open lock file, False if another trainer holds it, None where no lock can be made (read-only folder)."""
    try:
        import fcntl
        f = open(work / "run.lock", "a")
    except (ImportError, OSError):
        return None
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return False
    except OSError:
        f.close()
        return None
    _LOCKS.append(f)  # kept open (and locked) until this process exits; the training child does not inherit it
    return f


if __name__ == "__main__":
    sys.exit(main())
