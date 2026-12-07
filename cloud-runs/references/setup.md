# Setup (one time per machine)

Do this on every machine you run `cloud-runs` from: your laptop and any remote Linux server you use (over SSH).

## 1. uv

`uv` runs the scripts and the two official CLIs (nothing else is installed globally).

```bash
# macOS (Homebrew)
brew install uv
# Ubuntu / any Linux, also works on macOS
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Check: `uv --version`. The scripts need Python 3.11+, which `uv run --python '>=3.11'` fetches by itself.

## 2. Kaggle sign-in (access token file)

1. On kaggle.com, open **Settings → API** and create an access token. It starts with `KGAT_`. Copy it once; Kaggle will not show it again.
2. Save it to a file that only you can read:

```bash
mkdir -p ~/.kaggle
printf '%s' 'PASTE_THE_TOKEN_HERE' > ~/.kaggle/access_token
chmod 600 ~/.kaggle/access_token
```

3. Your Kaggle account must be phone-verified to use GPUs (a one-time step in the browser).
4. Set your username once, either in `compute.toml` (`[kaggle] username = "..."`) or `export KAGGLE_USERNAME=...`. Otherwise it is read from `kaggle config view`.

Rules: never paste the token into chat, `compute.toml`, a script or a commit. `doctor` only checks that the file exists and has mode 600; it never opens it.

The skill runs the Kaggle CLI as `uvx --python 3.12 --from kaggle==2.2.5 --with six kaggle ...`. The extra `six` is needed because that release forgets to declare it.

## 3. Colab sign-in

The official CLI signs in the first time you run any Colab command:

```bash
uvx --from google-colab-cli==0.8.1 colab usage
```

It prints a Google consent URL and asks you to paste the code Google shows back. This works over SSH, so it also works on a remote Linux server: open the URL in the browser on your laptop and paste the code in the server's terminal. The login is cached for next time.

- On a server with no desktop keyring the cached login may not be stored. That was not verified; if you are asked to sign in on every command, use the CLI's other mode (`--auth adc`, needs `gcloud auth application-default login` with the Colab scope) and tell the owner.
- Colab Pro compute units are shown by `colab usage` and in `plan`.

## 4. Verify

```bash
cr doctor
```

(Where `cr` is the short function from the end of `SKILL.md`, or the full `uv run ... cloud_runs.py` command.) Every line should say `ok`. On a remote Linux server also check that `tmux` is installed (`sudo apt install tmux`).
