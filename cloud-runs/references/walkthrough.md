# Walkthrough: empty project → first Kaggle run → the same run on Colab

Everything below works without an agent. `cr` is the short command from the end of `SKILL.md`; define it once per shell:

```bash
SKILL=~/.claude/skills/cloud-runs          # the folder this skill was installed into
cr() { uv run --no-project --python '>=3.11' "$SKILL/scripts/cloud_runs.py" "$@"; }
```

Prerequisites: [setup.md](setup.md) done (uv, `~/.kaggle/access_token` with mode 600, Colab signed in).

## 1. A project with a tiny training script

```bash
mkdir -p ~/demo-run && cd ~/demo-run
cat > train.py <<'PY'
import json, os, pathlib, time
out = pathlib.Path(os.environ["OUT_DIR"])            # the platform tells us where to write
(out / "checkpoints" / "checkpoint-1").mkdir(parents=True, exist_ok=True)
(out / "checkpoints" / "checkpoint-1" / "state.json").write_text('{"step": 1}')
time.sleep(5)                                          # pretend to train
(out / "run_summary.json").write_text(json.dumps({"steps": 1, "note": "demo"}))
print("done")
PY
cr init
```

Edit `compute.toml`: set `entrypoint = "train.py"` (already the default), `[kaggle] dataset_prefix = "demo"` and, for a first free check, `accelerator = "none"` (CPU) in both `[kaggle]` and `[colab]`.

## 2. Check the setup

```bash
cr doctor
cr quota
cr remote
```

`quota` shows GPU/TPU hours left (Kaggle) or compute units (Colab); `remote` shows what exists on the platform for this project, any Colab VM still running, and your local runs. Both are read only. To try everything on a throwaway project first, write the canary project (see [canary.md](canary.md)):

```bash
cr canary --dir ~/cloud-runs-canary --username <YOUR_KAGGLE_USERNAME>
```

## 3. Kaggle: plan, approve, submit

```bash
cr plan --platform kaggle --name DEMO1
```

It prints the run id, hardware, file counts, the private dataset names, quota, and two digests: `PLAN-DIGEST` and (when the data must be uploaded) `DATA-DIGEST`. Nothing has been uploaded yet. Read it. If you are happy:

```bash
cr submit --approve <PLAN-DIGEST>
```

(With data files, add `--approve-data <DATA-DIGEST>`; this demo has none.) You can close the terminal now; Kaggle runs it.

## 4. Watch, read logs, collect

```bash
cr status <RUN_ID>
cr logs <RUN_ID> --follow
cr watch <RUN_ID>
cr collect <RUN_ID>
cat .cloud-runs/runs/<RUN_ID>/receipt.json
```

`watch` streams the run's log live and returns when the run finishes (use `--no-logs` for just state changes; inside `tmux` on a remote Linux server). `collect` downloads the outputs to `.cloud-runs/runs/<RUN_ID>/outputs/`, checks `run_summary.json` is there, and stores every output file's SHA-256 in the receipt.

## 5. Same project on a GPU

Set `accelerator = "NvidiaTeslaT4"` under `[kaggle]` and plan a new attempt (the attempt number goes up by itself):

```bash
cr plan --platform kaggle --name DEMO2
cr submit --approve <PLAN-DIGEST>
```

## 6. The same run on Colab

No code change: only the platform changes. Set `accelerator = "T4"` (or `"none"` for a CPU check) under `[colab]`. On a remote Linux server start `tmux` first (`tmux new -s runs`):

```bash
cr plan --platform colab --name DEMO3
cr submit --approve <PLAN-DIGEST>
cr watch <RUN_ID> --interval 120
cr collect <RUN_ID>
```

(If your project has data files, `plan` also prints a `DATA-DIGEST`; add `--approve-data <DATA-DIGEST>` to `submit`. This demo has none.) `watch` stays attached and pulls checkpoints; `collect` verifies everything, then stops the VM. If a run is lost or you change your mind (only after the owner agrees):

```bash
cr cancel <RUN_ID> --yes
cr delete <RUN_ID> --yes
```

## What each command does under the hood

| You type | Official CLI calls (through `uvx`, pinned) |
|---|---|
| `plan` (Kaggle) | `kaggle datasets files`, `kaggle quota --format json` (read only) |
| `submit` (Kaggle) | `kaggle datasets create/version`, `kaggle datasets status`, `kaggle kernels push` |
| `watch` / `status` (Kaggle) | `kaggle kernels status` |
| `collect` (Kaggle) | `kaggle kernels output` |
| `submit` (Colab) | `colab new`, `colab upload`, `colab exec` |
| `watch` (Colab) | `colab exec` (poll), `colab download` (checkpoints) |
| `collect` (Colab) | `colab download`, then `colab stop` |

Copy-paste problems? [troubleshooting.md](troubleshooting.md).
