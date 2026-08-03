# Project Forge production deployment

## Architecture and platform

The Phase 7 target is Render, described by `render.yaml`:

```text
Public HTTPS
  |-- project-forge-ui (Streamlit, one starter instance)
  `-- project-forge-api (FastAPI + one embedded bounded worker)
        |-- Render PostgreSQL
        `-- encrypted persistent disk at /app/storage
```

The worker is deliberately embedded in the single API instance. This lets workflow
generation and the API share the same persistent artifact disk, avoids Redis and a
second worker service, and guarantees one intended processor. PostgreSQL is the
durable work queue. Streamlit reaches FastAPI on Render's private network.

Render persistent disks are single-service and disable zero-downtime deploys. This is
an accepted MVP tradeoff. The API remains fixed at one instance while it uses local
persistent artifact storage. Moving artifacts to managed object storage is required
before horizontally scaling the API.

## Required environment variables

The Blueprint supplies non-secret defaults and prompts for secrets.

| Variable | Production value |
| --- | --- |
| `APP_ENV` | `production` |
| `APP_VERSION` | `0.7.0` |
| `DATABASE_URL` | Render PostgreSQL connection string |
| `ARTIFACTS_DIR` | `/app/storage/artifacts` |
| `WORKER_ENABLED` | `true` |
| `FORGE_API_KEY` | Render-generated; shared privately with UI |
| `OPENAI_API_KEY` | Secret entered during Blueprint creation |
| `FORGE_UI_PASSWORD` | Secret entered during Blueprint creation |
| `FORGE_API_URL` | API private `host:port`, injected by Render |

Guardrail variables are documented in `.env.example`. Production startup fails fast
if PostgreSQL, the API key, the worker, or an absolute artifact path is missing.

## Deployment

1. Push the repository to a private GitHub or GitLab repository.
2. In Render, choose **New > Blueprint** and select the repository.
3. Review the paid resources before applying: two starter web services, one
   basic PostgreSQL database, and a 1 GB persistent disk.
4. Enter `OPENAI_API_KEY` and a strong `FORGE_UI_PASSWORD` when prompted.
5. Apply the Blueprint and wait for both health checks to pass.
6. Obtain the generated `FORGE_API_KEY` only if running the verification script.
7. Verify the deployment:

```powershell
.\scripts\verify_deployment.ps1 `
  -ApiUrl https://project-forge-api.onrender.com `
  -UiUrl https://project-forge-ui.onrender.com `
  -ApiKey $env:FORGE_API_KEY
```

Render terminates inbound TLS and redirects HTTP to HTTPS. Do not commit `.env` or
copy secrets into `render.yaml`.

## Migrations

`alembic upgrade head` is the API pre-deploy command. It runs against PostgreSQL
before a new application version starts. The Docker command also runs migrations in
the local production Compose stack.

Before deployment, produce PostgreSQL SQL without connecting to a database:

```powershell
$env:DATABASE_URL = "postgresql+psycopg://forge:secret@localhost/project_forge"
alembic upgrade head --sql
```

No Phase 7 schema migration is required; the existing generic JSON, timestamp,
foreign-key, and index definitions compile for PostgreSQL.

## Rollback

1. Stop new workflow creation by temporarily setting `MAX_ACTIVE_WORKFLOWS=1` and
   allow active work to finish, or cancel it from the UI.
2. Create a database backup and confirm the artifact disk snapshot is current.
3. Use Render's rollback action to deploy the previous known-good image.
4. Run `alembic current` from the service shell.
5. Downgrade Alembic only when the previous application cannot read the current
   schema. Review the downgrade first because it can delete data.
6. Run the deployment verification script.

## Backups and restore

Paid Render PostgreSQL provides managed backups and point-in-time recovery. The
persistent disk receives automatic daily snapshots. Keep both retention settings
enabled and periodically test restores in a non-production environment.

For an additional logical database backup from a trusted machine with PostgreSQL
client tools installed:

```powershell
$env:DATABASE_URL = "postgresql://..."
.\scripts\backup_database.ps1 -Destination D:\secure-forge-backups
```

The script writes a custom-format dump and its SHA-256 checksum. Restore only into a
prepared target database after stopping application writes:

```powershell
.\scripts\restore_database.ps1 `
  -BackupPath D:\secure-forge-backups\project-forge-TIMESTAMP.dump `
  -ConfirmRestore
alembic upgrade head
```

Artifact restore uses the Render disk snapshot workflow. Validate a restored package
by downloading it through the API and comparing its stored checksum.

## Logs, health, and errors

- `/health` is the public process-liveness check.
- `/ready` verifies PostgreSQL and writable artifact storage and reports worker mode.
- `/_stcore/health` checks Streamlit.
- Application logs are JSON on standard output and include request ID, method, path,
  status, duration, workflow ID when relevant, and exception traces.
- Use the Render Logs page for each service. Search by request ID or workflow ID.
- The API returns sanitized error bodies; details remain in service logs.

## Worker recovery

The production worker polls PostgreSQL in batches of one. Conditional task updates
prevent duplicate execution. On startup it finds tasks that remained `running` beyond
`STALE_TASK_MINUTES`, marks interrupted agent runs failed, and either returns the task
to `pending` without erasing its attempt count or fails it when attempts are exhausted.
Cancellation is observed between tasks. Shutdown waits up to
`GRACEFUL_SHUTDOWN_SECONDS` for current work before cancellation.

## Cost and resource controls

Project Forge enforces:

- a global or per-run workflow cost ceiling;
- a UTC daily estimated-cost ceiling;
- a token ceiling per workflow;
- a maximum number of pending/running workflows;
- a maximum persisted artifact size per workflow;
- bounded tasks, attempts, revisions, runtime, file size, and worker batch size.

Render service plans and the Blueprint's single-instance configuration bound CPU and
memory. The local production Compose file additionally declares memory limits.

## Local production rehearsal

Set strong temporary values without committing them, then run:

```powershell
$env:POSTGRES_PASSWORD = "replace-me"
$env:FORGE_API_KEY = "replace-me"
$env:FORGE_UI_PASSWORD = "replace-me"
docker compose -f compose.production.yml up --build
```

Exercise creation, UI access, cancellation, restart recovery, artifact persistence,
and the verification script. Stop and restart the stack without deleting volumes to
verify persistence. `docker compose down -v` intentionally destroys rehearsal data.

## Known limitations

- A Render deployment has not occurred until an authorized account applies the
  Blueprint and supplies secrets.
- The persistent disk limits the API to one instance and introduces short deployment
  downtime.
- In-flight external model calls cannot be resumed exactly; stale tasks retry within
  the existing attempt bound.
- Cost is estimated from agent/provider usage and is not a billing-system guarantee.
- PostgreSQL migration SQL is tested offline; a live PostgreSQL integration test
  requires Docker or a managed test database.
