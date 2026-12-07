---
name: cloud-runs
description: "Use when the user wants to run, train or fine-tune a project's script on Kaggle or Google Colab GPUs from the terminal instead of the browser: submit a run, watch it, collect outputs, check GPU quota. One command shape and one per-project compute.toml for both platforms (Kaggle = fire-and-forget batch, Colab = supervised VM). Not for local GPUs or other clouds."
---

# cloud-runs

Run a project's training script on **Kaggle** (default) or **Colab** from the terminal. Your code stays unchanged between the two platforms: the script reads `INPUT_DIR`, writes `OUT_DIR`, and finishes by writing `run_summary.json`.

## Rules (always)

1. **Ask the owner before every run push.** Run `plan`, show the plan, wait for an explicit yes, then `submit --approve <PLAN-DIGEST>`. Never submit on your own judgement, never reuse an old digest after files changed.
2. **A changed or new data upload needs its own yes**: pass `--approve-data <DATA-DIGEST>` only after the owner confirmed the data upload. Colab needs it every run (each VM starts empty).
3. **`cancel` and `delete` always ask**, and only run with `--yes` after the owner agreed. `delete` removes the whole shared Kaggle runner notebook (all its versions).
4. **Everything is private.** Datasets and notebooks are always created private; never change visibility, never add a public flag.
5. **Know what ships.** `plan` lists every file that would be uploaded (hidden files flagged); show that list to the owner. Secret-looking files and private folders are never shipped whatever the patterns say (see compute-toml.md).
6. **No secrets anywhere**: not in `compute.toml`, args, source, logs or receipts. Never print, copy or open `~/.kaggle/access_token`. The remote run uses only public sources (pip, public Hugging Face models).
7. **Never kill a running `watch`.** On a remote Linux server (over SSH) run it inside `tmux`; on the Mac it wraps itself in `caffeinate`. If it dies, `status` and `collect` reattach by run id (Kaggle runs keep going without you; Colab runs need the VM alive).
8. **No SSH, tunnels, proxies or multiple accounts** on Colab, and no keep-alive tricks on either platform. Free-tier rules are strict; see [references/colab.md](references/colab.md).
9. **A run that asks for a GPU or TPU never silently runs on the CPU.** The runner stops it as `failed_hardware` (unless `allow_cpu_fallback = true` was approved), and `collect` warns when requested and observed hardware differ. Read the `hardware:` line.
10. **Report what is proven.** A passing plan or upload is not a finished run: check `run_summary.json` and the receipt.

## How to run

One-time install of this skill: `npx skills add SKT27182/skills -g`. Then use the folder this `SKILL.md` lives in as `<skill>`:

```bash
uv run --no-project --python '>=3.11' <skill>/scripts/cloud_runs.py <verb> [options]
```

Python 3.11+ is fetched by `uv` if missing; the scripts are stdlib only. First-time setup (token file, Colab sign-in): [references/setup.md](references/setup.md).

| Verb | What it does | Needs the owner's yes |
|---|---|---|
| `init` | write a `compute.toml` skeleton | no |
| `doctor` | check uv, sign-in, quota (never prints credentials) | no |
| `quota` | GPU/TPU hours left (Kaggle) or compute units (Colab), read only | no |
| `remote` | what this project has on Kaggle (datasets, versions, notebook), Colab VMs still running (they cost units), and local run receipts, read only | no |
| `canary` | write the canary test project into an empty folder (`--big-mib N` adds large random data); see [references/canary.md](references/canary.md) | no |
| `plan` | dry run: stage files, show hardware, quota, files, plan digest. Uploads nothing | no |
| `submit` | upload and start the run named by the plan (`--approve`, `--approve-data`) | **yes, every run push** |
| `status` | state of a run: queued, running, complete, error, cancelled, lost, unknown, not-started (Colab: `submit` failed before launching) | no |
| `logs` | show the run's log (`--follow` to stream) | no |
| `watch` | follow a run until it finishes, streaming its log live (`--no-logs` for state changes only); on Colab also pulls checkpoints | no |
| `collect` | download outputs, verify `run_summary.json`, write hashes to the receipt | no |
| `cancel` | stop a run (Kaggle: explains the browser step) | **yes, `--yes`** |
| `delete` | delete remote objects of a run | **yes, `--yes`** |

Exit codes: 0 ok, 2 usage or config error, 3 refused (missing approval or changed files), 4 remote failure, 5 verification failure.

## The loop

1. `init` once per project, edit `compute.toml` ([references/compute-toml.md](references/compute-toml.md)).
2. `doctor`.
3. `plan --platform kaggle --name <EXPERIMENT_ID>` (extra training args go last after `--`). Show the output; ask.
4. `submit --approve <PLAN-DIGEST> [--approve-data <DATA-DIGEST>]`.
5. `watch <RUN_ID>` (inside `tmux` on the VM), then `collect <RUN_ID>`.
6. Read the receipt: `<project>/.cloud-runs/runs/<run_id>/receipt.json` (hardware, digests, versions, output hashes).

Full example with manual commands: [references/walkthrough.md](references/walkthrough.md). To test the skill itself on a real account (a Mac, Colab, a remote Linux server), follow [references/canary.md](references/canary.md); a new session can resume from there.

## Choosing a platform

- **Kaggle (default):** fire-and-forget. After `submit` you can close the terminal. Free, about 30 GPU hours per week (check `doctor`). T4 ×2 (`NvidiaTeslaT4`). GPU runs can wait in Kaggle's queue for hours (free; does not count against `timeout_h`): debug on CPU first. See [references/kaggle.md](references/kaggle.md).
- **Colab (Pro):** use when Kaggle quota is exhausted, a bigger GPU than T4 is needed (L4, A100, H100 where your plan allows), for a TPU (`V5E1`, JAX preinstalled), or when Kaggle's GPU queue is long (a free-tier T4 or v5e-1 TPU was granted at once in testing). The VM can be reclaimed, so checkpoints are pulled to this machine during the run. See [references/colab.md](references/colab.md).

The same `compute.toml` and training script work on both; only `--platform` changes.

## Receipts and files

- Receipts, plans and staged bundles live under `<project>/.cloud-runs/` (suggest gitignoring it).
- Every run records the hardware it really got, on both platforms: each GPU's name, GPU memory and driver, any TPU, CPU model and count, RAM (and the container limit), and free disk. It is printed as one line in the run log and by `collect`, and stored in the receipt (`hardware`).
- The receipt carries registry columns for your experiment log: `hardware_id`, `environment_hash`, `checkpoint_hash`, `gpu_hours` (wall-clock hours of the run), plus `hardware_requested`/`hardware_observed`, code and data digests, git commit and dirty flag, and every output file's SHA-256.
- A run id looks like `EXP1_LORA_S42-a1-1a2b3c4d` (experiment id, attempt, code digest).
- Problems: [references/troubleshooting.md](references/troubleshooting.md).

## Optional extra: a short `cr` command

Not required. Put this in your shell profile to type `cr plan ...` instead of the long form (set `SKILL` to the folder this skill was installed into):

```bash
SKILL=~/.claude/skills/cloud-runs
cr() { uv run --no-project --python '>=3.11' "$SKILL/scripts/cloud_runs.py" "$@"; }
```

There is deliberately no PyPI package or `uvx`-from-GitHub command: the skill is plain scripts, nothing to publish or keep in sync.
