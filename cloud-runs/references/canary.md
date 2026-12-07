# Canary runbook: test the skill on a real account

Use this to re-verify `cloud-runs` on any machine (a Mac, a remote Linux server over SSH) or after changing the scripts. The canary is a tiny project that checks the whole loop with real Kaggle or Colab: data upload and integrity, the pinned pip install, the GPU, checkpoints, receipts. Define `cr` as in [walkthrough.md](walkthrough.md).

**Rules.** Never submit without the owner's explicit yes. Each run push needs its own yes (every `plan` has a new digest), and a changed data upload needs a separate yes (`--approve-data`). Show every `plan` output first. Nothing here touches real project data; the canary data is dummy or random.

## Setup (once per machine)

```bash
cr canary --dir ~/cloud-runs-canary --username <YOUR_KAGGLE_USERNAME>
cd ~/cloud-runs-canary
cr doctor
cr quota
cr remote
```

`canary` refuses a non-empty folder. Add `--big-mib 64` to write a 64 MiB and a 6 MiB random file next to the small ones (for the large-data stage); the expected SHA-256 of every data file goes to `expected_data_sha.json`, which is never uploaded.

## Kaggle stages

Each stage: `plan`, show it, wait for the yes, `submit`, `watch`, `logs`, `collect`, then read the receipt (`.cloud-runs/runs/<run id>/receipt.json`).

```bash
cr plan --platform kaggle --name CANARY1
cr submit --approve <PLAN-DIGEST> --approve-data <DATA-DIGEST>
cr watch <RUN_ID> --interval 15
cr logs <RUN_ID>
cr collect <RUN_ID>
```

| Stage | What | Expected (as seen on a real account) |
|---|---|---|
| **Stage 0** | `doctor`, `quota`, `plan`: read only | token mode 600, quota readable, `plan` lists every file and shows `upload: required` |
| **Stage 1** | CPU run (`accelerator = "none"`) | two private datasets and notebook version 1 created; run takes about 16 s; data hash printed by the run equals your local hash; no GPU quota used; the receipt's runner status says `inputs: unpacked` (Kaggle unpacks the uploaded archive) or `tar` |
| **Stage 2** | rerun after changing code; then an identical rerun | changed code: only the code dataset gets a new version, data skipped; identical: both skipped (dataset versions unchanged), new notebook version, `submit` takes a few seconds; attempt number goes up |
| **Stage 3** | T4 run: set `accelerator = "NvidiaTeslaT4"` | `hardware_id` is `2x Tesla T4`, torch sees both GPUs, `gpu_hours` filled, Kaggle's own counter moves by about 0.01 h |
| **Stage 4** | large data: canary with `--big-mib 64`, about 70 MiB | data upload approved separately; every remote file hash equals `expected_data_sha.json`; files are symlinked, not copied; then an identical rerun skips the upload |
| **Stage 5** | failure paths: a script that crashes after writing its summary; `cancel` | run reported `error`, `collect` refuses and the receipt says `collect_failed`; `cancel` prints the browser steps (Kaggle's CLI cannot cancel) |

For a **TPU** stage set `accelerator = "TpuV5E8"` in `[kaggle]` (uses the TPU quota shown by `quota`) and plan with `-- --tpu`. If the platform does not give a TPU the run stops as `failed_hardware` (it once silently ran on a CPU instead); a pass shows `TPU` in the `hardware:` line and a quota drop. The receipt's `hardware.tpu` records what was detected; the first real TPU run is the real test of that detection, and it needs a script that actually uses JAX or torch_xla.

After every stage open kaggle.com once and confirm the datasets and the notebook show **Private**. `status` can show `queued` first; that is normal.

## Live-log stage (both platforms)

Plan with `-- --tick 240` (CPU is enough). The canary prints one line per second with the time it was sent and never flushes; run `watch` with its output piped into a file and compare each line's arrival time with its `sent=` time. Lines must arrive seconds after they were sent, not in a block at the end; on Colab a checkpoint is pulled during the run.

## Colab stages

Same project, same `compute.toml` (the `[colab]` section). On a remote Linux server start `tmux` first. The VM must stay alive for the whole stage.

```bash
cr plan --platform colab --name CANARY1
cr submit --approve <PLAN-DIGEST> --approve-data <DATA-DIGEST>
cr watch <RUN_ID> --interval 60
cr collect <RUN_ID>
cr remote
```

Run the same stages: CPU first, then `accelerator = "T4"`, then large data (it goes through the chunked, checksummed upload), then a deliberate loss test (stop the VM while `watch` runs, from the browser or with `colab stop -s <its cr-... session>`: `watch` must say the VM was lost after three failed polls and name the last pulled checkpoint).

To resume after the loss test, put the pulled checkpoint's state into the data folder and plan a new attempt (the canary accepts `--resume <file in data/>`):

```bash
tar -xOf .cloud-runs/runs/<RUN_ID>/checkpoints/checkpoint-30.tar ./state.json > data/resume.json
cr plan --platform colab --name CANARY5 -- --tick 60 --resume resume.json
```

The run prints `resuming from tick 30`, continues at tick 31, and the receipt records `resumed_from_step: 30`.

| Colab stage | Expected (as seen on a real free-tier account, 7 Dec 2026) |
|---|---|
| CPU, `-- --tick 150` | live lines about 0.4 s after they are printed; a checkpoint pulled during the run; `collect` stops the VM; `status` afterwards stays `complete` |
| T4 | `hardware: 1x Tesla T4 (15360 MiB ...)`, torch sees one T4 |
| large data (`--big-mib 64`) | every hash equals `expected_data_sha.json` |
| crash (`-- --crash`) | `watch` says `error`, `collect` refuses (exit 5) and keeps the VM; `cancel --yes` stops it |
| lost VM | `watch` says `lost` and names the last pulled checkpoint; the resumed attempt completes |
| `cancel --yes` while running | exit 0, `status` says `cancelled`, `colab sessions` lists nothing | Afterwards `remote` must show no VM `STILL RUNNING`; if one is, `cancel <RUN_ID> --yes` after the owner agrees. Colab TPU: set `[colab] accelerator = "V5E1"` and plan with `-- --tpu`. Seen on a free-tier account: the `hardware:` line shows `TPU v5e-1, 1x TPU v5 lite`, and `run_summary.json` has `tpu.platform: tpu`, the device list (`TPU_0(...)`), `result_devices` (where the matmul result lives) and `matmul_s`; the receipt's `hardware_id` is `TPU v5e-1 (1x TPU v5 lite)`.

## On a remote Linux server (over SSH)

1. Copy the skill folder to the server, install `uv` (see [setup.md](setup.md)), create `~/.kaggle/access_token` with mode 600, sign in to Colab (paste-code flow).
2. Repeat Setup and every stage above; start `watch` inside `tmux`.
3. Compare receipts with the Mac's: same code and data digests mean the same bytes; environment hashes can differ because the platform images change.

## What to record

For each stage write down the run id, the plan digest, the quota before and after, any behaviour that differed from "Expected", and what was changed in the scripts. Fix surprises test-first and rerun the unit tests before the next stage.

## Cleanup (only with the owner's yes)

The canary leaves small private datasets and one notebook. `delete <RUN_ID> --yes` removes the whole `crcanary-runner` notebook (all versions); the skill never deletes datasets, so remove `crcanary-code` and `crcanary-data` in the browser. `cleanup` of Colab means making sure `remote` shows no running VM.
