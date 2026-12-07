"""Writes the cloud-runs canary: a tiny project that exercises the whole loop on a real account.

It checks the data path (hash of every data file, reported symlink vs copy), the pinned pip install, the GPU (if any),
checkpoints and run_summary.json, and records what the remote machine really is. Stdlib only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from common import ConfigError, RefusedError

TRAIN_PY = '''"""cloud-runs canary: follows the training-script contract and reports what it saw."""
import hashlib, json, os, pathlib, sys, time
import humanize  # installed by cloud-runs from requirements-remote.txt (pinned)

inp = pathlib.Path(os.environ["INPUT_DIR"])
out = pathlib.Path(os.environ["OUT_DIR"])
print("INPUT_DIR:", inp, "| OUT_DIR:", out, "| cwd:", os.getcwd(), flush=True)

files = {}
t0 = time.time()
for p in sorted((inp / "data" / "data").glob("*")):
    h, n = hashlib.sha256(), 0
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(block)
            n += len(block)
    files[p.name] = {"size": n, "sha256": h.hexdigest(), "is_symlink": p.is_symlink(), "real_path": os.path.realpath(p)}
read_s = time.time() - t0
total = sum(v["size"] for v in files.values())
print(f"read {len(files)} data files, {humanize.naturalsize(total)} in {read_s:.1f}s ({total / 1e6 / max(read_s, 1e-9):.0f} MB/s)", flush=True)
for name, v in files.items():
    print(f"  {name}: {v['size']} bytes sha256 {v['sha256'][:12]} symlink={v['is_symlink']}", flush=True)

cuda = {}
try:
    import torch
    cuda = {"torch": torch.__version__, "available": torch.cuda.is_available(), "count": torch.cuda.device_count(),
            "names": [torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())]}
    if torch.cuda.is_available():
        x = torch.randn(2048, 2048, device="cuda")
        cuda["matmul_ok"] = bool((x @ x).sum().item() == (x @ x).sum().item())
except Exception as e:  # report instead of crashing: the canary wants to see what happened
    cuda["error"] = repr(e)
print("cuda:", cuda, flush=True)

tpu = {}
if "--tpu" in sys.argv:  # TPU stage: the training script itself owns the TPU (cloud-runs only inspects it in a subprocess)
    try:
        import jax
        import jax.numpy as jnp
        devs = jax.devices()
        tpu = {"jax": jax.__version__, "platform": devs[0].platform, "count": len(devs), "kind": getattr(devs[0], "device_kind", None),
               "devices": [str(d) for d in devs]}
        x = jnp.ones((2048, 2048))
        t0 = time.time()
        y = (x @ x).block_until_ready()
        tpu["matmul_s"] = round(time.time() - t0, 3)  # includes compiling the matmul once
        tpu["result_devices"] = sorted(str(d) for d in y.devices())  # where the result really lives
        tpu["matmul_ok"] = bool(float(y.sum()) == 2048.0 * 2048 * 2048)
    except Exception as e:  # report instead of crashing: the canary wants to see what happened
        tpu["error"] = repr(e)
    print("tpu:", tpu, flush=True)

resumed = None
if "--resume" in sys.argv:  # lost-VM stage: a new attempt starts after the tick saved in a pulled checkpoint (put in data/)
    state = json.loads((inp / "data" / "data" / sys.argv[sys.argv.index("--resume") + 1]).read_text())
    resumed = int(state["tick"])
    print(f"resuming from tick {resumed}", flush=True)

if "--tick" in sys.argv:  # live-log proof: one line per second (never flushed here) and a checkpoint every 30 s
    seconds = int(sys.argv[sys.argv.index("--tick") + 1])
    for i in range((resumed or 0) + 1, seconds + 1):
        print(f"tick {i}/{seconds} sent={time.time():.2f}")
        if i % 30 == 0:
            tmp = out / "checkpoints" / f".tmp-{i}"
            tmp.mkdir(parents=True, exist_ok=True)
            (tmp / "state.json").write_text(json.dumps({"tick": i}))
            tmp.rename(out / "checkpoints" / f"checkpoint-{i}")
        time.sleep(1)

ck = out / "checkpoints" / "checkpoint-1"
ck.mkdir(parents=True, exist_ok=True)
(ck / "state.json").write_text(json.dumps({"step": 1}))
(out / "run_summary.json").write_text(json.dumps({
    "steps": 1, "resumed_from_step": resumed, "python": sys.version.split()[0], "cuda": cuda, "tpu": tpu, "humanize": getattr(humanize, "__version__", "?"),
    "data_read_seconds": round(read_s, 2), "data_total_bytes": total, "data_files": files}, indent=1))
if "--crash" in sys.argv:  # stage 5: a run that wrote its summary and then failed must never be reported as a success
    print("crashing on purpose after writing run_summary.json", flush=True)
    sys.exit(3)
print("done", flush=True)
'''

TOML = '''# compute.toml for the cloud-runs canary
[run]
entrypoint = "train.py"
args = []
requirements = "requirements-remote.txt"

[code]
include = ["train.py", "requirements-remote.txt"]

[data]
include = ["data/*"]

[kaggle]
accelerator = "none"          # CPU first (free). Use "NvidiaTeslaT4" for the GPU stage, "TpuV5E8" for TPU.
internet = true
timeout_h = 0.25
dataset_prefix = "crcanary"
{username}
[colab]
accelerator = "none"          # CPU first. Then "T4" etc. as your plan allows.
checkpoint_poll_min = 1
'''

_USER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")


def write_canary(dest: Path, username: str | None = None, big_mib: int = 0) -> list[str]:
    """Write the canary project into an empty (or new) folder. Returns the files written, relative to `dest`."""
    if username is not None and not _USER_RE.match(username):
        raise ConfigError(f"invalid username {username!r}")
    if not isinstance(big_mib, int) or big_mib < 0:
        raise ConfigError("big_mib must be a whole number >= 0")
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise RefusedError(f"{dest} is not empty; the canary is only written into a new or empty folder")
    (dest / "data").mkdir(parents=True, exist_ok=True)
    (dest / "train.py").write_text(TRAIN_PY)
    (dest / "requirements-remote.txt").write_text("humanize==4.11.0\n")
    (dest / "compute.toml").write_text(TOML.format(username=f'username = "{username}"\n' if username else ""))
    (dest / "data" / "a.txt").write_text("alpha\n")
    (dest / "data" / "b.txt").write_text("beta\n")
    if big_mib:
        mid = max(1, big_mib // 10)
        for name, mib in ((f"big_{big_mib}mib.bin", big_mib), (f"mid_{mid}mib.bin", mid)):
            with open(dest / "data" / name, "wb") as f:
                for _ in range(mib):
                    f.write(os.urandom(1024 * 1024))  # incompressible, so the upload size is real
    expected = {}
    for p in sorted((dest / "data").iterdir()):
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for block in iter(lambda: f.read(8 * 1024 * 1024), b""):
                h.update(block)
        expected[p.name] = {"size": p.stat().st_size, "sha256": h.hexdigest()}
    (dest / "expected_data_sha.json").write_text(json.dumps(expected, indent=1))  # local ground truth: never shipped
    return sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file())
