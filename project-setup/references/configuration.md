# Configuration and secrets

Read when creating `.env`, `.env.example`, `scripts/configure_env.py`, the `Settings` class, or Vite/Compose config loading.

## Overview

- One private root `.env` (git-ignored) and one committed `.env.example` listing every variable, with required values and safe non-secret defaults.
- `scripts/configure_env.py` creates and reconciles `.env`, generating missing secrets. It uses only the Python standard library so it runs before any dependency is installed (`make setup` calls it first).
  *Owner's choice:* the script is described by these rules and written fresh per project, not copied from a bundled template. Use project-specific variable names, DB roles, schema names and configurable ports derived from the repo. Include only secrets for the components actually selected.
  *Why:* secrets are generated, never typed or committed, and re-running setup never breaks a working environment.

## Inputs and precedence

- Resolve the repo root from the script's location. Read `.env.example` and the existing `.env`; accept an explicit root argument so tests can use a temp directory.
- **Keep existing values**, including valid custom keys that are not in the template. Fill missing values from generated candidates or template defaults. An empty field for a generated secret counts as missing; an intentionally empty optional setting stays empty.
- Resolve non-secret settings (host, port, database name) first, then derive dependent values. Build database URLs from the resolved host, port and name, with URL-encoded components. Keep separate host-side and in-container addresses where they differ.
- **Preserve explicit custom URLs.** If a changed host/port/name conflicts with an existing URL, report the mismatch and require an explicit regenerate/update choice; never silently discard credentials.
- Process-environment overrides may take precedence at runtime; document how that interacts with the file. Never adopt shell secrets into files implicitly.

## Private, repeatable writes

- Generate JWT signing keys, bootstrap passwords and database credentials with the `secrets` module. Generate encryption keys only if the project encrypts data.
- **Never rotate** existing keys or credentials in routine setup. Never regenerate a missing encryption key as if existing encrypted records were unaffected; document backup and rotation consequences instead.
  *Why:* silently changing a database password or signing key locks you out of your own data and sessions.
- Use a well-defined dotenv format with a tested parser/writer, or a deliberately limited documented one. Spaces, quotes, `#`, `=`, `$` and empty values must round-trip; reject unsupported multiline syntax with a clear error. Generate secrets from a dotenv-safe alphabet (`secrets.token_urlsafe` or hex), and test a documented subset of syntax with **all three consumers** (Python, Vite, Compose), since each parses dotenv slightly differently (notably `$` interpolation and quotes). Map container variables explicitly in Compose.
- Load dotenv with real parsers in Python and Vite; pass Compose its env file explicitly. Prefer a launcher that supplies parsed variables over Make `include` or shell `source`.
  *Why:* those use different grammars and can treat data as code.
- **Atomic, private write:** create a temp file in the destination directory with mode `0600` before writing any secret, flush it, then atomically replace the target. Serialize concurrent writes if concurrent setup is possible.
  *Why:* a crash can never leave a half-written or world-readable secrets file.
- Print variable *names* needing attention and the file location, never values. Keep secrets out of git, image build contexts, examples, validation errors and logs.

## Consumers

- **Python:** a typed `Settings` class (pydantic-settings) pointing at the absolute root `.env`, with `SettingsConfigDict(env_file=..., extra="ignore", hide_input_in_errors=True)`. *Why:* the root file is shared with Vite and Compose, and by default unrelated keys raise errors. In production, containers get real environment variables and no dotenv file. Validate required secrets, ports, connection settings, pool bounds and limits. Use `SecretStr` and hide input values in validation errors. Fail startup clearly on missing or invalid values; check safe non-development settings if there is an environment mode.
- **Vite:** point its env directory at the repo root. Only `VITE_*` variables are public; signing keys, provider API keys and DB credentials stay server-side. Use a dev `/api` proxy where appropriate. Frontend env values are build-time public inputs; document how production builds receive them.
  *Why:* anything reaching the browser bundle is public.
- **Production containers** receive only the settings they need. The runtime API gets its application database URL, never bootstrap or migration credentials; the migration job gets its own role; infrastructure gets only its own settings.

## Verification

Test with temporary synthetic files only; never real secrets. Cover: first creation, stable reruns, retained custom and provider settings, newly added template keys, blank required-secret replacement, special-character round trips, template-derived URLs, mismatch detection, `0600` permissions, malformed input and an interrupted write.
