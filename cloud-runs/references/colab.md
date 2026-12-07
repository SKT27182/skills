# Colab backend

Supervised: Colab is a live VM, not a job queue. `submit` creates a VM, starts your script on it as a detached process, and this machine then polls it. **The terminal running `watch` must stay alive**, and the VM can still be reclaimed at any time, so checkpoints are pulled to this machine while the run is going.

## What `submit` does

1. Reuses the run's VM if one exists (a retry must not create a second VM), otherwise `colab new -s cr-<run id> --gpu <accelerator>`.
2. Uploads `remote_runner.py`, the code bundle, the data bundle (every run: a fresh VM is empty, hence `--approve-data` each time), their marker files and `run.json`, all in **verified chunks of at most 32 MB** (SHA-256 per chunk, whole-file hash checked on the VM).
3. Starts the runner detached on the VM. It installs your pinned requirements, sets `INPUT_DIR=/content/input` and `OUT_DIR=/content/out`, runs your entrypoint and writes `/content/out/runner_status.json`.

`watch` then polls every `checkpoint_poll_min` minutes (override with `--interval`). When the newest checkpoint under `/content/out/checkpoints/` is new, it is tarred on the VM, downloaded in verified chunks (a bad chunk is fetched again, up to 3 tries), written to `.cloud-runs/runs/<run_id>/checkpoints/`, and the VM-side temporary files are removed.

`collect` downloads the whole `/content/out` the same way, extracts it into the destination (existing files there are never deleted), verifies `run_summary.json`, records output hashes and `resumed_from_step` in the receipt, downloads the run log, and **only then stops the VM**. If anything fails verification the VM is kept running and its name is in the error message so you can recover files; stop it later with `cancel <run id> --yes`.

## Hardware

`accelerator` is passed to `colab new`: `T4`, `L4`, `G4`, `H100`, `A100` (GPU), `V5E1` or `V6E1` (TPU; `V5E1` proven on the free tier, see below), `none` (CPU). What you get depends on your plan and availability; `plan` shows your compute units (`colab usage`). With Colab Pro, units are spent while the VM exists, so `collect` (or `cancel`) promptly.

## Limits to plan around

- Sessions are limited (about 12 hours on Pro, longer on Pro+) and idle VMs are reclaimed. Google does not publish fixed numbers; treat any VM as disposable.
- Disk and memory are those of the VM you get; check with `nvidia-smi`, `free -h`, `df -h /content` inside a run if it matters.
- Everything on the VM is lost when it is reclaimed. Anything you need must be a checkpoint under `$OUT_DIR/checkpoints/` or in the final outputs.

## Not done here, on purpose

- No SSH, tunnels, proxies, remote desktops or "bypass the notebook" tricks. Google's terms restrict these on every tier and on the free tier even more (and paid plans lose the exemption when units run out).
- No Drive mounting, no Colab Secrets (they can only be set in the browser). Data moves through verified chunk transfer; models come from the public Hugging Face Hub.
- No keep-alive tricks and no multiple accounts.

## Gotchas

- A VM is declared **lost** only after three failed polls in a row *and* a missing session, so a short network blip never triggers it. Every error message for a Colab run names the VM (`cr-...`) and the command that stops it (`cancel <run id> --yes`), because a failed run's VM keeps spending compute units until stopped.
- If `submit` fails before the trainer is launched, `status` says `not-started` and records nothing; run the same `submit` again (it reuses the VM), or `cancel` to stop the VM. It still needs the owner's yes.
- A retry of `submit` never starts a second trainer: it first checks whether this run's trainer was already launched on the VM and adopts it.
- `collect` marks a run complete only when `run_summary.json` exists *and* the runner reports `state: complete`; otherwise the files are downloaded for inspection, the VM is kept, and the run is `collect_failed`.
- If the VM is lost, `watch` says so (exit 4) and names the last checkpoint pulled to this machine. Resume by planning and submitting a **new attempt** whose training args point at that checkpoint; your script decides how to resume.
- After `collect` (verified) or `cancel`, `status` and `watch` report `complete` / `cancelled` from the receipt and never ask the stopped VM again.
- A second `submit` of the same run id with different args, data or hardware is refused (it never adopts the other plan's trainer); plan a new attempt instead. VM names include a hash of the project folder, so two projects with the same run id never share a VM.
- The runner holds a lock in its work folder, so a run's trainer can never be started twice on one VM.
- If `colab new` fails or times out, Colab may still have created the VM: run `remote`, look for the named session, then run the same `submit` again (it reuses the VM). Nothing is stopped automatically.
- Whether a run keeps going if your terminal is killed was not verified against a real account. Do not rely on it: keep `watch` alive.
- The newest checkpoint is chosen by modification time inside `$OUT_DIR/checkpoints/`. A script that checkpoints elsewhere will still be fully collected at the end, just not rescued mid-run.

## Hardware that was actually allocated

The runner records, before your script starts: each GPU (name, GPU memory, driver, compute capability from `nvidia-smi`), any TPU (environment variables such as `TPU_ACCELERATOR_TYPE`, `/dev/accel*` devices, and a JAX or torch_xla probe), CPU model and count, RAM (with the container limit if lower), and free disk. It is printed as `cloud-runs: hardware: ...` in the log, stored in `runner_status.json` and in the receipt under `hardware`, and `collect` prints it. Framework probes (torch, JAX) always run in a short-lived subprocess that exits before your script starts, so the runner never holds GPU memory or a TPU lock. Only an allowlist of TPU variable names is read; no other environment value is recorded.

## Live logs

`watch` streams the run's log live by default (`--no-logs` turns it off). Each live tick is one `colab exec` that prints new lines as they appear on the VM for up to 50 s (`--interval` changes the tick length, max 60), then reports the state; checkpoints are still pulled only every `checkpoint_poll_min` minutes. Your script does not need `flush=True`: the remote runner runs it unbuffered. Carriage-return progress bars (tqdm) are shown as they redraw, and a finished run's log is always printed to the end.

What a real free-tier CPU VM did (7 Dec 2026): inside a tick a line reached this machine 0.2 to 1 s after the script printed it. Between ticks there is a gap of about 5 to 13 s while the next `colab exec` connects, so lines printed then arrive together at the start of the next tick. That is why ticks are long.

`logs <run> --follow` uses the same live ticks (seen for real: lines about 0.5 s after they were printed). A tick that fails after printing some lines never prints them again: the VM reports how far it got as it goes.

## What real Colab did (free tier, 0 compute units, 7 Dec 2026)

- CPU and T4 VMs were both granted, also two at once. A T4 run's `hardware:` line read `1x Tesla T4 (15360 MiB each, driver 580.82.07)`, and torch `2.14.1+cu130` saw it.
- 73 MB of data (a 64 MiB and a 6 MiB random file) went through the chunked upload with every hash matching.
- A script that wrote its summary and then exited non-zero: `watch` said `error`, `collect` refused (exit 5) and kept the VM, `cancel --yes` stopped it.
- Stopping a VM from outside during `watch` (`colab stop -s ...`): `watch` said `lost` about a minute later and named the last pulled checkpoint; a new attempt resumed from it.
- `quota` can show an active assignment that is not one of ours (for example a notebook open in the browser). cloud-runs only lists and stops its own `cr-...` sessions.

## TPU (seen for real, free tier, 7 Dec 2026)

Set `[colab] accelerator = "V5E1"` (one TPU v5e chip; `V6E1` is the other choice the CLI offers, not tried). Nothing to install: the TPU VM came with JAX 0.11.2 and `libtpu` preinstalled, and also torch 2.14.1 with a `tpu` backend registered; a pinned requirements file that does not touch `jax`/`libtpu` installed without conflicts. Do not pin `jax` unless you also pin the matching `jax[tpu]`/`libtpu`, or JAX may silently fall back to the CPU.

What the run saw: `hardware: no GPU | TPU v5e-1, 1x TPU v5 lite | 24 CPU (AMD EPYC 7B13) | 50.52 GB RAM`; `jax.devices()` = `[TPU_0(process=0,(0,0,0,0))]`; a 2048x2048 `jnp` matmul (including its compile) took 0.55 s and its result lived on `TPU_0`. The VM was granted at once; submit to finished took about 30 s. The receipt records `hardware.tpu` (`TPU_ACCELERATOR_TYPE: v5e-1`, `PJRT_DEVICE: TPU`, JAX `TPU v5 lite`) and `hardware_id` `TPU v5e-1 (1x TPU v5 lite)`; no `/dev/accel*` devices exist on this VM, detection comes from those variables and the JAX probe. The usage rate shown by `quota` was 3.43 units/hour while the TPU was assigned.

Your script owns the TPU: cloud-runs only probes it in a short-lived subprocess before your script starts, so nothing else holds it. With JAX use `jax.devices()` / `jnp` as usual; with PyTorch use `torch_xla` (cloud-runs records it if present). A run that asks for a TPU but gets none stops as `failed_hardware`.

After `collect` stops a TPU VM, `colab sessions` and `remote` show it gone at once, but `colab usage` can keep counting an active assignment for a few minutes (a stopped TPU VM: about 3.5 minutes at 3.43/hour, then 0). That is Colab's accounting catching up, not a VM of ours.

## Dropped connections (seen for real)

The `colab` CLI (0.8.1) sometimes loses its connection to the VM: it prints `RuntimeError: Connection was lost.` and then **never exits**. On a free CPU VM this happened to 1 of 6 bare `colab exec` calls and twice in one 4-minute run. The VM and the training are not affected. cloud-runs stops the CLI as soon as it prints that line (instead of waiting for the hard time limit) and:

- in `watch`: prints `cloud-runs: live log tick failed (...); retrying`, reports `unknown` once and carries on;
- in `submit`, uploads and downloads: retries the step (safe steps only; the training launch is never repeated blindly, a retry of `submit` first checks whether the trainer already started).

The per-call limits (60 s for a short call plus 30 s grace, more for large transfers) were never the cause of a failure: a healthy call took 3 to 5 s. The `submit` that once failed with `command timed out after 90s ... --timeout 60` was this hang, not a slow VM.
