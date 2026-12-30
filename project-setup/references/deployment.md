# Development and production setup

Read when writing Compose files, Dockerfiles, service startup order or production commands.

## Names: projects, images, containers

*Owner's choice. Why:* `docker ps`, `docker images` and `docker volume ls` should show which app and service something belongs to.

- **Set a top-level `name:` in every Compose file:** `<app>_dev` in `compose.dev.yaml`, `<app>_prod` in `compose.prod.yaml` (lowercase).
  *Why:* Compose otherwise uses the folder name, which is `infra` for every project. Two apps on one machine, or dev and prod of one app, would then share containers, networks and **database volumes**.
- **Set `image:` for every service you build:** `<app>_<role>`, for example `infra-hub_web` (frontend), `infra-hub_api` (backend), `infra-hub_worker`. A one-shot job that runs backend code, such as migrations, reuses the `_api` image.
- **Tag with a version or short git SHA** (`image: infra-hub_api:${IMAGE_TAG:?set IMAGE_TAG}`), supplied by the Makefile; never only `latest`. *Why:* a running container can be traced to its commit, and rollback has a target.
- Do not set `container_name`; Compose derives `<app>_prod-api-1` from the project and service names. *Why:* fixed container names prevent scaling and clash across projects.
- Adding or changing `name:` on an **existing** project makes Compose start with new, empty volumes. The old data still exists under the old name: migrate it, or point the volume at it with an explicit `name:`, and tell the owner first.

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
- **Frontend image:** built in a build stage with `pnpm install --frozen-lockfile`, served by the chosen production web server with SPA routing and `/api` routing (see below).
- **No** source bind mounts, reload flags, development servers or Vite preview in production. *Why:* those exist for development speed and are slow, insecure or unstable under real load.
- Add a `.dockerignore` at each build-context root (or `<Dockerfile>.dockerignore` beside a Dockerfile) excluding `.env` and its variants, secrets, virtualenvs, `node_modules`, local data and logs. Use BuildKit secret mounts for private build credentials. *Why:* otherwise secrets get baked into image layers.
- Pin image versions explicitly. Give every service a `healthcheck`, a suitable restart policy and persistent volumes where needed. Expose one documented public entry point; keep databases and internal services private.
- **Limit logs and resources for every service.** Share the log settings through a YAML anchor, and size the limits for the app and host (the numbers are examples). *Why:* Docker's default `json-file` logs grow until the disk is full, and one leaking service can take down everything else on the host.

  ```yaml
  x-logging: &logging
    driver: json-file
    options: { max-size: "10m", max-file: "5" }

  services:
    api:
      logging: *logging
      deploy:
        resources:
          limits: { cpus: "1.0", memory: 512M }
  ```

- Install only the optional dependency sets the service needs (`uv sync --locked --no-dev --extra <name>`), and name them in the Dockerfile.
- Order startup with Compose: jobs wait on `depends_on: condition: service_healthy`, and dependents wait on `service_completed_successfully` for one-shot jobs. Probe Postgres over TCP (`pg_isready -h 127.0.0.1`) so its temporary init-time socket does not look ready.
- Before application traffic is admitted: provision DB roles, run migrations once under concurrency control, and create the initial admin if needed (a one-shot job or documented ordered commands).
- Inject secrets at runtime and require operator-provided credentials; keep production values separate from local ones. If production secret files are used, keep them private and untracked.
- Containers write JSON application logs to stdout/stderr. Document where persistent data lives and how operators back it up and restore it.

## Reverse proxy, HTTPS and security headers

*Owner's choice:* no fixed proxy. Choose per project, and state the choice and reason in one line:

| Situation | Use |
|---|---|
| The server, company or repo already has a proxy | that one; do not add a second public proxy |
| New single server with a public domain, nothing decided | Caddy: it obtains and renews HTTPS certificates itself. Start from [../assets/Caddyfile.example](../assets/Caddyfile.example) |
| Company-issued certificates, Nginx experience in the team, or a need for Nginx features | Nginx; for public certificates also set up renewal (for example certbot) |

Whichever is used:

- There is one public entry point. It serves the frontend and forwards `/api`; the API and database publish no ports.
- **Security headers are always set**, once, in the proxy: `Strict-Transport-Security` (once HTTPS works), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy` and a `Content-Security-Policy`. The Caddy example has the values; use the same ones in Nginx. Adjust the policy to what the app really loads and test the app in a browser with it, but do not loosen `script-src`. *Why:* a strict policy limits what injected script can do, such as stealing a bearer token.
- In Nginx, add `always` to each `add_header` so error responses get it too. A `location` with its own `add_header` normally drops all inherited ones, so repeat or include the full set there. *Why:* headers otherwise disappear on some routes without any error.
- Keep certificates in persistent storage (for Caddy, a named volume on `/data`). *Why:* requesting new ones on every recreate can hit the certificate authority's rate limits.
- For an internal or on-prem hostname, ask which certificate applies: the company's, or a private CA that clients must trust (`tls internal` in Caddy).
- If a load balancer in front already does HTTPS, let the proxy listen on HTTP and trust forwarded headers only from that load balancer.
- Uvicorn trusts forwarded headers only from the proxy (`--proxy-headers --forwarded-allow-ips=<proxy address or network>`). *Why:* otherwise the app sees the proxy's address for every client, which breaks per-IP login throttling, or trusts a spoofed one.
- Check the headers with `curl -I` on a page, an asset, an `/api` route and an error response.

## Dev and prod must agree

Finish only when development and production configs match on service names, environment variable names, routes (use a relative `/api` and an explicit proxy in both; add a CORS origin allowlist only for genuinely cross-origin setups), and startup order. Host-vs-container addresses and published ports legitimately differ; make each difference explicit. *Why:* mismatches are what makes "works in dev, fails in prod".

## Validation

- Validate Compose interpolation with synthetic settings, inspect the Dockerfiles, and build or smoke-test images when the environment allows.
- Do not expose resolved real secrets through `docker compose config` output.
- Provide production commands (`make prod-build`, `prod-up`, `prod-down`, `prod-logs`) and documentation, but do not deploy unless the user asks. Preparing production config is not authorization to deploy.
