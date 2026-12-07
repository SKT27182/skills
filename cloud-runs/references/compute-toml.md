# compute.toml and the training-script contract

`compute.toml` sits in the project root. It says what to ship and how to run it. Unknown keys and wrong types are rejected with the key named (exit 2). All paths are relative to the project folder and must stay inside it.

## Schema

```toml
[run]
entrypoint = "train.py"            # required. Must be matched by [code].include
args = ["--epochs", "2"]           # default arguments; `plan ... -- <args>` replaces them for one run
outputs = ["out/**"]               # informational for now: `collect` downloads everything the run wrote
requirements = "requirements-remote.txt"   # optional: pinned pip file, installed on the remote machine; it must be matched by [code].include
allow_cpu_fallback = false         # default false: if you ask for a GPU/TPU and the machine has none, the run STOPS before your script starts

[code]                             # required. Small, re-uploaded every run
include = ["*.py"]
exclude = ["**/__pycache__"]

[data]                             # optional. Large, re-uploaded only when its hash changes (always, on Colab)
include = []

[kaggle]                           # optional section per platform
accelerator = "NvidiaTeslaT4"      # exact machine shape; "none" = CPU
internet = true                    # needed for pip and the public model download
timeout_h = 5                      # hours; Kaggle's own ceiling still applies
dataset_prefix = "myproject"       # slug-safe: lowercase letters, digits, hyphens
username = "your-kaggle-name"      # optional; else KAGGLE_USERNAME or `kaggle config view`

[colab]
accelerator = "T4"                 # T4, L4, G4, H100, A100, or TPU V5E1 / V6E1; "none" = CPU
checkpoint_poll_min = 10           # how often `watch` pulls the newest checkpoint
```

Patterns: `*` stays inside a folder, `**` crosses folders, `?` is one character. They are matched by cloud-runs itself, so the same patterns select the same files on every Python version and on both machines. A pattern that matches nothing is an error (you would otherwise train on missing files), and `plan` lists every file that will be uploaded.

**Never shipped, whatever the patterns say:** `.git/`, `.cloud-runs/`, `.venv/`, `venv/`, `node_modules/`, `__pycache__/`, `.kaggle/`, `.ssh/`, `.aws/`, `.env` and `.env.*`, `*.pem`, `*.key`, `id_rsa*`, `id_ed25519*`, anything with `access_token` in its name, `kaggle.json`, `.DS_Store`. Links that point outside the project are refused. If a file you really need has one of these names, rename it or load it from the public Hub inside the run.

`dataset_prefix` names the Kaggle objects: `<you>/<prefix>-code`, `<you>/<prefix>-data` (both private) and the notebook `<you>/<prefix>-runner`.

## Accelerator guard

When `accelerator` names a GPU or TPU, the remote runner checks what the machine really has before your script starts. If there is no GPU (or no TPU) the run stops with state `failed_hardware`, prints why, and nothing is wasted. This exists because it really happened: a TPU request on Kaggle silently produced an ordinary CPU session. Set `allow_cpu_fallback = true` only if you want the run to continue on the CPU anyway; the choice is part of the plan you approve, and `collect` still prints a WARNING for such runs.

## Where results land

`collect` puts what your script wrote to `$OUT_DIR` directly in `.cloud-runs/runs/<run id>/outputs/` (for example `outputs/adapter/`, `outputs/run_summary.json`), the **same on Kaggle and Colab**, so local code that reads results does not care which platform ran. Kaggle also drops its own log file there.

## The training-script contract

The platform is hidden from your script. It only has to do four things:

1. **Read inputs** from `INPUT_DIR`. The code is extracted to `$INPUT_DIR/code` (the working directory, with your project-relative layout). The data is extracted to `$INPUT_DIR/data` with the same project-relative paths.
2. **Write everything** to `OUT_DIR`.
3. **Checkpoint** resumable state under `$OUT_DIR/checkpoints/<name>` (a file or a folder such as `checkpoint-500`). The newest by modification time is the one pulled during a Colab run. Write to a temporary name and rename it when complete (a poll can otherwise catch a half-written checkpoint). Honour a resume argument if you want runs to be restartable.
4. **Finish by writing `$OUT_DIR/run_summary.json`.** A run that exits 0 without it is reported as failed. Put final metrics, steps and elapsed seconds in it, plus `"resumed_from_step": N` if it resumed (copied into the receipt).

```python
import json, os, time
from pathlib import Path

inp, out = Path(os.environ["INPUT_DIR"]), Path(os.environ["OUT_DIR"])
train_files = inp / "data" / "data/train"                       # project-relative path under data/
t0 = time.time()
# ... train; every N steps: save a resumable checkpoint to out / "checkpoints" / f"checkpoint-{step}"
(out / "run_summary.json").write_text(json.dumps({"final_loss": 0.12, "steps": 22100, "seconds": time.time() - t0}))
```

Requirements file: pin everything **except torch** (the platform's CUDA build is used and recorded in the receipt). Kaggle's image may already contain some packages; pinned versions are installed over them. Example `requirements-remote.txt`:

```text
sentence-transformers==5.7.0
transformers==4.57.6
peft==0.22.0
accelerate==1.16.0
huggingface-hub==0.36.2
datasets==5.0.1
```

Remote runs have internet but no secrets: models come from the public Hugging Face Hub at a pinned revision. Never read tokens from the environment.

## Worked example

A project `my_project/` whose training script is `src/train.py`, with its prepared data under `data/processed/`. `compute.toml` goes in `my_project/`:

```toml
[run]
entrypoint = "src/train.py"
args = ["--config", "configs/lora.yaml", "--seed", "42"]
requirements = "requirements-remote.txt"

[code]
include = [
  "src/**/*.py",
  "configs/*.yaml",
  "requirements-remote.txt",
]
exclude = ["**/__pycache__", ".venv/**"]

[data]
include = ["data/processed/*.parquet"]

[kaggle]
accelerator = "NvidiaTeslaT4"
internet = true
timeout_h = 5
dataset_prefix = "myproj"

[colab]
accelerator = "T4"
checkpoint_poll_min = 10
```

Then one run per experiment, with your experiment id as `--name` so the receipt lines up with your own experiment log (`gpu_hours`, `hardware_id`, `environment_hash`, `checkpoint_hash`):

```bash
cr plan --platform kaggle --name EXP1_LORA_S42 -- --config configs/lora.yaml --seed 42
```

`train.py` itself is yours: the skill needs only the four points above.

## Same code on both platforms

Proven on real accounts (7 Dec 2026) with a LoRA fine-tune of a small public BERT: one project folder, no file edited between runs (SHA-256 of every file identical before and after), run on Kaggle CPU, Colab CPU and Colab T4. All three receipts carry the same code, data and requirements digests; all three runs went from 0.485 to 1.000 accuracy, their adapters reloaded to the same score on the Mac, and the collected `outputs/` folders have the same layout.

What you set per platform, in `compute.toml` only (never in the script):

| | Kaggle | Colab |
|---|---|---|
| section | `[kaggle]`: `accelerator`, `internet`, `timeout_h`, `dataset_prefix`, `username` | `[colab]`: `accelerator`, `checkpoint_poll_min` |
| CPU | `accelerator = "none"` | `accelerator = "none"` |
| GPU | `"NvidiaTeslaT4"` (gives 2x T4) | `"T4"` (gives 1x T4); `"L4"`, `"A100"`, `"H100"` where your plan allows |
| TPU | `"TpuV5E8"` | `"V5E1"`, `"V6E1"` |
| data upload | once, then skipped while unchanged (`--approve-data` only when it changes) | every run (`--approve-data` every time: each VM starts empty) |

What the script can notice (it should not depend on any of it):

| | Kaggle (seen) | Colab free tier (seen) |
|---|---|---|
| `INPUT_DIR` / `OUT_DIR` | `/tmp/cloud-runs/input`, `/kaggle/working/out` | `/content/input`, `/content/out` |
| Python | 3.13 | 3.13 |
| preinstalled torch | 2.11 (CPU image) | 2.14 (`+cpu` or `+cu130` on T4) |
| CPU / RAM | 4 CPU, about 32 GB | 2 CPU, about 13.6 GB |
| GPU when asked | 2x Tesla T4 | 1x Tesla T4 |

Results agree but are not bit-identical: different torch builds and CPUs give adapter files with different bytes and the same accuracy. Pin what matters in your requirements file (the smoke test pinned `transformers` and `peft`; both platforms installed the same versions). The only difference in the collected outputs: Kaggle also puts its notebook log (`<prefix>-runner.log`) in `outputs/`; on Colab the run log is saved next to the receipt as `run.log`.

