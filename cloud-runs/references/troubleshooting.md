# Troubleshooting

Exit codes: 2 usage or config, 3 refused (approval or changed files), 4 remote failure, 5 verification failure.

| Symptom | Cause and fix |
|---|---|
| `refused: approval does not match the current plan` (exit 3) | A file, an argument or the hardware changed after `plan`. Run `plan` again, show it, use the new digest. |
| `refused: no approval given` / `unknown plan digest` | `submit` needs `--approve <PLAN-DIGEST>` from a `plan` run in this project folder. |
| `the data dataset must be uploaded or updated` | Add `--approve-data <DATA-DIGEST>` after the owner confirmed the data upload. |
| `run <id> was already submitted` | That attempt already ran. `plan` again for a new attempt. |
| `requirements file '…' is not in the code bundle` | Add the requirements file to `[code].include`; otherwise the remote install would fail after quota is spent. |
| `Kaggle did not confirm the push` | Kaggle printed an error (the CLI still exits 0). Read the message, fix it, run the same `submit` again if the run is `staged`. |
| Receipt status `push_unconfirmed`, `a previous push … may have reached Kaggle` | The push result is unknown. Check the `<prefix>-runner` versions in the browser; then `plan` again (new attempt). |
| Run fails at setup with `dataset version mismatch` | A newer upload replaced the dataset while your run was queued. `plan` and `submit` again. |
| `collect`: `the run did not finish cleanly` / `no runner_status.json` | The training script crashed after writing a summary, or the runner died. `logs` shows why. On Colab the VM was kept: recover files, then `cancel <run id> --yes`. |
| Run ends `failed_hardware`: `requested a TPU/GPU but the machine has no …` | The platform gave a CPU session. On Kaggle check that your account is fully verified for accelerators and that the accelerator name is valid for your account; on Colab check your plan and availability. Nothing was run. Retry, or set `allow_cpu_fallback = true` to run on the CPU on purpose. |
| `include pattern '…' matched no files` | Fix the pattern in `compute.toml` (paths are relative to the project folder). |
| `entrypoint '…' is not in the code bundle` | Add the entrypoint's path to `[code].include`. |
| `refusing …: it is a link that points outside the project` | A symlink in a matched path leaves the project; copy the file in or drop the pattern. |
| `compute.toml: unknown key(s) in [kaggle]: acelerator` | Typo. The message names the key. |
| `ModuleNotFoundError: No module named 'six'` when running `kaggle` by hand | Kaggle 2.2.5 forgot a dependency. Use `uvx --python 3.12 --from kaggle==2.2.5 --with six kaggle ...`; `cloud-runs` already does. |
| `doctor`: `access_token file … permissions are 644` | `chmod 600 ~/.kaggle/access_token`. |
| `doctor`: `kaggle login / quota` fails | Token missing, wrong, or revoked: create a new one (see setup.md). Account must be phone-verified for GPUs. |
| `cannot determine your Kaggle username` | Set `[kaggle].username` or `export KAGGLE_USERNAME=…`. |
| `dataset … not ready after 900s` | Kaggle is still processing the upload. Run the same `submit` again later: finished uploads are skipped. |
| Kaggle `status` stays `queued` (seen for over 4 hours on a T4) | Kaggle has not allocated an accelerator. Waiting costs no quota, but check Your Work > Active Events on kaggle.com: a running session, including an open notebook editor with a started session, holds a GPU slot and makes batch runs queue behind it; stop it there. If Active Events lists only the queued run, nothing of yours is blocking it: this is Kaggle's own T4 scheduling, which shows no reason (confirmed on a real account, the version page just says Queued with empty logs). A run you stop in the browser ends as `cancelled`. If the queue is just long: waiting costs no quota and does not count against `timeout_h`, so you can close the terminal and `status`/`collect` later; or cancel in the browser and use `--platform colab`. A CPU run proves everything except the GPU details. |
| Kaggle run ends `cancelled` with `Kaggle says: Your notebook was stopped because it exceeded the max allowed execution duration.` | The run took longer than `[kaggle].timeout_h` and Kaggle stopped it (status `CANCEL_ACKNOWLEDGED`). It did run: `logs` shows how far it got and `collect` downloads what it wrote, but it is not complete. Raise `timeout_h` (and checkpoint so a new attempt can resume), then `plan` a new attempt. Only a run cancelled without such a message, while still queued, never started. |
| `logs` says `no saved log exists yet` | Kaggle saves the log only when the run ends. Use `logs <run> --follow` or `watch <run>`; on a queued run `--follow` waits (one note) until it starts. |
| Kaggle `status` is `unknown` | Unexpected text from Kaggle. Retry, or open the run in the browser. |
| Run ends `error`, message mentions `failed_pip` | A pinned requirement could not be installed (version missing, no internet). `logs` shows the pip line. |
| `collect`: `no run_summary.json` (exit 5) | Your script exited without writing `$OUT_DIR/run_summary.json`. Fix the script. On Colab the VM was kept running; recover files, then `cancel <run id> --yes`. |
| `collect`: checksum or chunk errors (exit 5) | A transfer was corrupted three times in a row. On Colab the VM is still up: run `collect` again. |
| Colab: `the Colab VM … was lost` | The VM was reclaimed or stopped. The message names the last checkpoint pulled to this machine; plan a new attempt that resumes from it. |
| Colab: `watch` shows `unknown` once in a while | A single poll timed out or the CLI lost its connection; `watch` carries on. If the VM is gone it reports `lost`. |
| Colab: `RuntimeError: Connection was lost.` / `the CLI lost its connection` | The `colab` CLI dropped its connection to the VM (seen on free-tier VMs) and would hang forever; cloud-runs stops it at once and retries safe steps. If `submit` failed this way, run the same `submit` again: it reuses the VM and never starts a second trainer. |
| Colab asks you to sign in on every command | Credential cache is not persisting (headless server without a keyring). Use `--auth adc` and tell the owner. |
| `watch` stopped after an SSH drop (remote server) | Run it in `tmux` (`tmux new -s runs`). Kaggle runs are unaffected; for Colab check `status` at once. |
| Mac went to sleep during `watch` | Run via the normal command so it wraps itself in `caffeinate`; do not use `--no-keepalive`. |
| `cancel` on Kaggle only prints instructions | By design: the public CLI cannot cancel. Use Your Work → Active Events in the browser. |

Still stuck: run `cr doctor`, then look at `.cloud-runs/runs/<run id>/receipt.json` and the run's `logs`.
