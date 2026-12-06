# Development and production setup

Read when writing Compose files, Dockerfiles, service startup order or production commands.

## Development

- Application services (API, frontend) run **on the host** with hot reload and local virtual environments. Compose runs only the infrastructure (PostgreSQL and similar) from `infra/compose.dev.yaml`.
  *Why:* hot reload is fast and debuggers attach easily; only the awkward parts are containerized.
- Bind dev infrastructure to loopback by default, use configurable ports, named persistent volumes and healthchecks. For the official Postgres image 18 and newer, mount the volume at `/var/lib/postgresql` (older images use `/var/lib/postgresql/data`); verify data survives container recreation, and document major-version upgrade and restore steps. Check that ports are free and allow overrides.
- Host apps connect through published host ports. Containerized apps connect through Compose **service names** and internal ports; never use `127.0.0.1` inside a production container. Configure both addresses explicitly.
- Keep three steps separate: app setup, infrastructure start, schema bootstrap. A full-stack start command may run them in order.
- Foreground dev (`make dev`) stops all its children on interrupt. Background commands track this project's own PIDs, never "everything named vite".

## Production, from day one

*Owner's choice:* write production config at the start of every deployable project, not later.
*Why:* Dockerizing late usually exposes hidden host assumptions.

- Files: `infra/compose.prod.yaml` plus a Dockerfile for each deployable service. Keep dev and prod config clearly separate.
- **Backend image:** built from locked dependencies, runtime dependencies and needed system packages only, runs as a **non-root** user where feasible. *Why:* a compromised process then has no root rights in the container.
- **Frontend image:** built in a build stage with `pnpm install --frozen-lockfile`, served by a production web server with SPA routing and `/api` routing.
- **No** source bind mounts, reload flags, development servers or Vite preview in production. *Why:* those exist for development speed and are slow, insecure or unstable under real load.
- Add a `.dockerignore` at each build-context root (or `<Dockerfile>.dockerignore` beside a Dockerfile) excluding `.env` and its variants, secrets, virtualenvs, `node_modules`, local data and logs. Use BuildKit secret mounts for private build credentials. *Why:* otherwise secrets get baked into image layers.
- Pin image versions explicitly. Give every service a `healthcheck`, a suitable restart policy and persistent volumes where needed. Expose one documented public entry point; keep databases and internal services private.
- Order startup with Compose: jobs wait on `depends_on: condition: service_healthy`, and dependents wait on `service_completed_successfully` for one-shot jobs. Probe Postgres over TCP (`pg_isready -h 127.0.0.1`) so its temporary init-time socket does not look ready.
- Before application traffic is admitted: provision DB roles, run migrations once under concurrency control, and create the initial admin if needed (a one-shot job or documented ordered commands).
- Inject secrets at runtime and require operator-provided credentials; keep production values separate from local ones. If production secret files are used, keep them private and untracked.
- Containers write JSON application logs to stdout/stderr. Document where persistent data lives and how operators back it up and restore it.

## Dev and prod must agree

Finish only when development and production configs match on service names, environment variable names, routes (use a relative `/api` and an explicit proxy in both; add a CORS origin allowlist only for genuinely cross-origin setups), and startup order. Host-vs-container addresses and published ports legitimately differ; make each difference explicit. *Why:* mismatches are what makes "works in dev, fails in prod".

## Validation

- Validate Compose interpolation with synthetic settings, inspect the Dockerfiles, and build or smoke-test images when the environment allows.
- Do not expose resolved real secrets through `docker compose config` output.
- Provide production commands (`make prod-build`, `prod-up`, `prod-down`, `prod-logs`) and documentation, but do not deploy unless the user asks. Preparing production config is not authorization to deploy.
