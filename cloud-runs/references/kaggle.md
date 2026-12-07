# Kaggle backend

Fire-and-forget: after `submit`, the run lives on Kaggle. You can close the terminal, switch machines, and come back with `status`, `logs`, `collect`.

## What `submit` does (all private)

1. Stages your code and data into deterministic tar bundles under `.cloud-runs/stage/kaggle/`, each with a marker file whose name contains the content hash.
2. Uploads the **code** bundle as private dataset `<you>/<prefix>-code` (skipped if the hash is already there).
3. Uploads the **data** bundle as private dataset `<you>/<prefix>-data` only if its hash changed (this is the separate `--approve-data` yes).
4. Waits until Kaggle reports each dataset **ready for the new version** (a stale "ready" from the previous version does not count).
5. Writes a tiny `kernel.py` plus `kernel-metadata.json` (private, exact machine shape, internet on, the two datasets) and runs `kaggle kernels push` with `--accelerator` and a timeout in seconds. The notebook `<you>/<prefix>-runner` is reused; every run is a new version of it.

On the remote side `kernel.py` extracts `remote_runner.py` from the code dataset, which installs your pinned requirements, extracts the bundles outside `/kaggle/working`, sets `INPUT_DIR` and `OUT_DIR=/kaggle/working/out`, runs your entrypoint and writes `runner_status.json` (versions, GPUs; never the environment).

Equivalent raw commands, if you want to see or repeat them by hand: `kaggle datasets create|version -p <folder>`, `kaggle datasets status <ref> --format json`, `kaggle kernels push -p <folder> --accelerator NvidiaTeslaT4 -t <seconds>`, `kaggle kernels status|logs|output <owner>/<slug>/<version>`. Always through `uvx --python 3.12 --from kaggle==2.2.5 --with six kaggle ...`.

## Checks that protect a run

- **What runs is what you approved.** The code and data datasets are shared and reused, so `kernel.py` and the runner verify the mounted bundles against the digests in the approved plan (and the archive checksum). If a newer upload replaced a dataset while the run was queued, the run stops at setup (`failed_setup`, "version mismatch") instead of running other code.
- **Kaggle may unpack uploaded archives.** If the platform unpacks `bundle.tar`, the runner falls back to the unpacked files next to the marker and checks each file's SHA-256 against the marker. A first CPU canary run confirms which behaviour your account sees.
- **A push must be confirmed.** `kaggle kernels push` can print an error and still exit 0. The run only becomes `submitted` when Kaggle's output says the version was pushed and gives a version number. A clear error leaves the run `staged` (safe to retry). An unclear or failed push becomes `push_unconfirmed` and **blocks a blind retry** (it may have reached Kaggle): check the `<prefix>-runner` versions in the browser, then `plan` again for a new attempt.
- **Completion means the runner said so.** `collect` needs both `run_summary.json` and a `runner_status.json` with `state: complete`; a script that writes its summary and then crashes is reported as failed.

## Hardware

| `accelerator` | Meaning |
|---|---|
| `NvidiaTeslaT4` | T4 ×2 (16 GB each). Your script sees two GPUs; use one process unless you set up multi-GPU. |
| `TpuV5E8` | TPU v5e-8 (JAX/TensorFlow workloads only). First real attempt: Kaggle accepted the shape and silently ran a plain CPU session (the account's accelerator verification was not complete); the `failed_hardware` guard now stops such runs. See "TPU" below. |
| `none` | CPU only (good for a first canary run) |

P100 and TPU v3-8 were retired by Kaggle in 2026; do not use them. Other shapes (L4, A100, H100, RTX Pro 6000) exist but depend on your account; use the exact ID Kaggle lists, and keep a T4 plan as the default.

## Limits to plan around

- GPU quota is about 30 hours per week (TPU about 20); the real number comes from `kaggle quota`, shown by `plan` and `doctor`. A run is rejected or queued when it is exhausted.
- A session lasts at most 12 hours (9 for TPU). `timeout_h` should be below that; Kaggle's own ceiling always applies.
- `/kaggle/working` keeps up to 20 GB of output; everything there becomes the run's output. Inputs are extracted to `/tmp` so they are not saved again.
- Datasets: 200 GB each; private by default. Your corpus may include licensed text (for example MS MARCO-derived): it stays private.
- Phone verification is required for GPUs. Internet must stay on for pip and the model download.

## Gotchas

- **Cancel:** Kaggle's public CLI cannot cancel a run (it needs a session id it does not expose). `cancel` explains the browser step: Your Work → Active Events → stop. Then `status` should say `cancelled`.
- **Delete:** `kaggle kernels delete` does not accept a version, so `delete` removes the whole `<prefix>-runner` notebook and all its versions. Datasets are never deleted.
- **Secrets** (Kaggle Secrets) are set only in the web UI and are not used here: nothing in the remote run needs a token.
- A run whose script exits 0 but writes no `run_summary.json` is reported as an error.
- `status` can say `unknown` (Kaggle returned something unexpected); retry, check the receipt, or open the run in the browser.

## Hardware that was actually allocated

The runner records, before your script starts: each GPU (name, GPU memory, driver, compute capability from `nvidia-smi`), any TPU (environment variables such as `TPU_ACCELERATOR_TYPE`, `/dev/accel*` devices, and a JAX or torch_xla probe), CPU model and count, RAM (with the container limit if lower), and free disk. It is printed as `cloud-runs: hardware: ...` in the log, stored in `runner_status.json` and in the receipt under `hardware`, and `collect` prints it. Framework probes (torch, JAX) always run in a short-lived subprocess that exits before your script starts, so the runner never holds GPU memory or a TPU lock. Only an allowlist of TPU variable names is read; no other environment value is recorded.

## What the first real runs showed

From stages run on a real account (Dec 2026); re-check with the [canary runbook](canary.md) if Kaggle changes.

- **Kaggle unpacks uploaded archives.** The datasets contain `bundle/train.py`, not `bundle.tar`; the runner's unpacked-files path is what runs, and each file is checked against the marker's SHA-256. Receipts record `inputs: unpacked` (or `tar`). Data files are symlinked, not copied.
- **The notebook image** was Python 3.13 with `torch 2.11` and `transformers 5.20` preinstalled; pinned requirements are installed over them (pip prints a harmless resolver warning about other preinstalled packages). Pin what you need, except torch.
- **GPU queueing:** T4 runs start in seconds at times and sit `Queued`/`Starting...` for hours at others (one sat 4 h 20 min, then ran normally), with no message anywhere and no other session on the account; CPU runs start at once. Waiting costs no quota and does not count against `timeout_h` (that run had `timeout_h = 0.25` and completed). Submit and walk away: check later with `status`, then `collect`. Debug on CPU first so a GPU wait is never spent on a broken script. Need it now: cancel in the browser and use `--platform colab`.
- **Timings:** `submit` about 20 s when code changed, 5 s when nothing changed; a trivial CPU run about 16 s; status goes `queued`, `running`, `complete`.
- **Quota** from `kaggle quota`: GPU 30 h and TPU 20 h per week, resetting on a fixed day; a T4 run of about 20 s moved the counter by 0.01 h.
- **Logs:** `kaggle kernels logs` prints a JSON array; `cloud-runs` renders the text. It also prints Kaggle's own notebook-conversion warnings; ignore them.
- **Exit codes:** `kaggle kernels push` can print an error and still exit 0 (handled), and the CLI needs `--with six` to start (handled).

## TPU

- Kaggle accepts `TpuV5E8` without complaint even when it will not give you a TPU. A first attempt "completed" on a CPU (JAX reported `platform: cpu`, TPU quota unchanged) because the owner's account verification for accelerators was not finished. cloud-runs now compares requested and observed hardware before your script starts (`failed_hardware`), so this cannot pass quietly.
- A TPU run needs a script that uses JAX or torch_xla. The canary's `--tpu` option lists the TPU devices with JAX and runs a matrix multiply; pass it as `plan ... -- --tpu`. Check the `hardware:` line and the receipt's `hardware.tpu` after the run.

## Live logs

`watch` runs `kaggle kernels logs --follow` next to its status polling, so the log appears live while the run is going. If the stream drops it is restarted without repeating lines, and a run too short to be caught mid-way still has its whole log printed. `--no-logs` turns this off. Your script does not need `flush=True`: the remote runner runs it unbuffered.

What real Kaggle does (7 Dec 2026), so you know what to expect:

- The live stream is plain text and is shown verbatim (lines such as `[`, `,` or a JSON object are your script's own output). `logs` without `--follow` prints the saved log, which exists only after the run ends; before that it tells you to use `--follow` or `watch`. `--follow` on a queued run says once that it is waiting, then streams when the run starts.
- Lines arrive about 0.2 s after your script prints them.
- **Progress bars:** Kaggle's log capture sends a line only when it ends with a newline, so a `\r` progress bar (tqdm) appears all at once when the bar finishes, not refresh by refresh. Print a line per epoch or step if you want to see progress live.
- **Non-ASCII text in the live stream:** the pinned `kaggle` CLI (2.2.5) decodes the live stream as Latin-1. cloud-runs undoes that without changing the CLI (it runs only the live log calls with `PYTHONIOENCODING=latin-1:backslashreplace` and reads the result as UTF-8), so `π` or `█` come out right. One loss remains inside the CLI: a character whose UTF-8 bytes contain `0x85` (for example `✅`, Cyrillic `х`) cuts the rest of that line off in the live view, and the part before it is shown as a raw JSON fragment. A finished run's log (`logs <run>`, `logs <run> --follow`, and the replay at the end of `watch`) is always exact.
- A run that exceeds `timeout_h` is stopped by Kaggle and shows as `cancelled` with Kaggle's message (`... exceeded the max allowed execution duration`); `status`, `watch` and `collect` print that message and it is stored in the receipt as `failure_message`.
