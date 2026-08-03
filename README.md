# Project Forge

Project Forge is a lightweight runtime for structured multi-agent workflows. Phase 7
adds a production deployment target with PostgreSQL, persistent artifact storage,
authenticated API access, a bounded restart-aware worker, operational guardrails,
health checks, backups, and deployment verification. The Phase 6 Streamlit control
room remains the user interface and consumes only the FastAPI contract.

The deterministic `runtime_test` workflow remains available:

```text
EchoAgent -> TransformAgent -> ReviewerTestAgent -> Complete
```

The new `opportunity_discovery` workflow is:

```text
Market Research Agent
  -> Opportunity Agent
  -> Review Agent
       |- pass   -> concept-package.json + concept-package.md
       |- revise -> Opportunity Agent (maximum two revisions)
       `- reject -> failed workflow with diagnostic output
```

The `product_generation` workflow is:

```text
Approved ConceptPackage
  -> Product Planner Agent (typed ProductSpecification)
  -> Content Builder Agent (typed ProductContent)
  -> deterministic Package Generator
  -> deterministic Product Validator
  -> independent Quality Review Agent
       |- pass   -> frozen approved manifest and ZIP
       |- revise -> Content Builder Agent (maximum two revisions)
       `- reject -> failed workflow with preserved diagnostics
```

## Requirements

- Python 3.12
- Docker Desktop (optional)

## Local setup

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
alembic upgrade head
uvicorn app.main:app --reload
```

The API is available at `http://localhost:8000`, with interactive documentation at
`http://localhost:8000/docs`.

In a second PowerShell window, start the monitoring UI:

```powershell
.\scripts\run_ui.ps1
```

Open `http://localhost:8501`. The four screens are Start Run, Runs, Run Detail, and
Artifacts. Set `FORGE_UI_PASSWORD` to enable the lightweight access-password gate;
an empty value leaves a local development instance unlocked.

## Configuration

| Variable | Purpose | Default |
| --- | --- | --- |
| `APP_NAME` | Display name | `Project Forge` |
| `APP_ENV` | Runtime environment | `development` |
| `APP_VERSION` | Reported version | `0.7.0` |
| `FORGE_API_URL` | API base URL used by Streamlit | `http://localhost:8000` |
| `FORGE_API_KEY` | Optional local, required production API secret | empty |
| `FORGE_UI_PASSWORD` | Optional UI access password | empty |
| `DATABASE_URL` | SQLAlchemy connection URL | `sqlite:///./data/project_forge.db` |
| `OPENAI_API_KEY` | Required for live Phase 3 and 4 runs | empty |
| `OPENAI_MODEL` | Live agent model | `gpt-5.6-sol` |
| `OPENAI_REASONING_EFFORT` | Responses API reasoning effort | `medium` |
| `ARTIFACTS_DIR` | Writable artifact directory | `./artifacts` |
| `LOG_LEVEL` | Logging level | `INFO` |
| `MAX_TASKS_PER_WORKFLOW` | Workflow loop guard | `25` |
| `MAX_AGENT_ATTEMPTS` | Attempts allowed per task | `3` |
| `MAX_WORKFLOW_RUNTIME_MINUTES` | Wall-clock runtime limit | `30` |
| `MAX_ESTIMATED_COST_PER_WORKFLOW` | Estimated cost ceiling | `5.00` |
| `MAX_DAILY_ESTIMATED_COST` | UTC daily estimated-cost ceiling | `25.00` |
| `MAX_TOKENS_PER_WORKFLOW` | Combined input/output token ceiling | `250000` |
| `MAX_ACTIVE_WORKFLOWS` | Pending/running workflow ceiling | `3` |
| `MAX_ARTIFACT_STORAGE_BYTES_PER_WORKFLOW` | Artifact storage ceiling | `104857600` |
| `WORKER_ENABLED` | Use the database-backed production worker | `false` |
| `STALE_TASK_MINUTES` | Age at which restart recovery reclaims work | `35` |
| `MAX_OPPORTUNITY_REVISIONS` | Opportunity repair limit | `2` |
| `MAX_PRODUCT_REVISIONS` | Product repair limit | `2` |
| `MINIMUM_PRODUCT_QUALITY_SCORE` | Required reviewer overall score | `85` |
| `MAX_PRODUCT_FILE_SIZE_BYTES` | Maximum size for each generated file | `26214400` |

Copy `.env.example` to `.env` for overrides. Never commit real credentials.

## API

System endpoints:

- `GET /health`
- `GET /ready`
- `GET /api/v1/version`

Workflow endpoints:

- `POST /api/v1/workflows`
- `GET /api/v1/workflows`
- `GET /api/v1/workflows/{workflow_id}`
- `POST /api/v1/workflows/{workflow_id}/cancel`
- `POST /api/v1/workflows/{workflow_id}/retry`
- `GET /api/v1/workflows/{workflow_id}/tasks`
- `GET /api/v1/workflows/{workflow_id}/artifacts`
- `GET /api/v1/artifacts/{artifact_id}/download`

Start the deterministic three-agent workflow:

```powershell
$body = @{
  goal = "Test a three-agent workflow"
  workflow_type = "runtime_test"
} | ConvertTo-Json

Invoke-RestMethod `
  -Method Post `
  -Uri http://localhost:8000/api/v1/workflows `
  -ContentType application/json `
  -Body $body
```

The API returns `202 Accepted` and runs the workflow as an in-process FastAPI
background task. Query the returned workflow ID for its persisted tasks and agent
runs.

Start the Phase 3 workflow with the same endpoint:

```json
{
  "goal": "Find and define a useful digital product for independent home renovation contractors",
  "workflow_type": "opportunity_discovery"
}
```

`OPENAI_API_KEY` must be configured for this workflow. Automated tests inject a
mocked `LLMClient` and make no external requests.

## Phase 3 opportunity workflow

- `MarketResearchOutput` separates source notes into observed, inferred, and assumed
  claims and requires research evidence fields.
- `OpportunityAgent` proposes three to five candidates. Python code calculates the
  final score and selects the winner.
- `ReviewAgent` returns only `pass`, `revise`, or `reject`. Application code enforces
  the two-revision limit.
- Every opportunity and review version remains stored in its task output.
- Passing workflows write `artifacts/{workflow_id}/concept-package.json` and
  `concept-package.md`.

Scoring weights:

| Criterion | Weight |
| --- | ---: |
| Demand | 25% |
| Competition gap | 20% |
| Ease of creation | 15% |
| Usefulness | 20% |
| Differentiation | 10% |
| Marketplace suitability | 10% |

Prompts are versioned under `prompts/market_research/v1.md`,
`prompts/opportunity/v1.md`, `prompts/reviewer/v1.md`,
`prompts/product_planner/v1.md`, and `prompts/content_builder/v1.md`.

### Optional real run

After setting `OPENAI_API_KEY` and applying migrations:

```powershell
python -m app.cli.run_opportunity `
  "Find and define a useful digital product for independent home renovation contractors"
```

The command prints the workflow status and generated artifact paths. The default
model and reasoning effort can be overridden through the environment.

## Phase 4 product workflow

The Product Planner decides the exact four-file bundle and validates safe basename
filenames. The Content Builder supplies structured rows, sections, listing copy, and
tags. It cannot write files. The final stage uses deterministic Python generators,
validates content against the plan, writes through a temporary directory, and moves
the complete bundle into place only after every file succeeds.

The tracker is CSV by design, which keeps the MVP in one Python container and remains
portable to Excel, Google Sheets, and other spreadsheet applications. Each successful
workflow writes:

```text
artifacts/{workflow_id}/product/
|-- v1/
|   |-- project-tracker.csv
|   |-- launch-checklist.pdf
|   |-- quick-start-guide.pdf
|   |-- marketplace-listing.md
|   |-- manifest.json
|   `-- product-package.zip
|-- v2/                         # only when a revision is requested
`-- approved/
    |-- manifest.json
    `-- product-package.zip
```

Each version manifest records the product and workflow IDs, generation timestamp,
prompt versions, model information, and SHA-256 checksum, byte size, MIME type, and
artifact type for every source product file. The ZIP includes those source files plus
the manifest. The database stores every version, the final approved copies, and their
approval metadata.

### Build an approved concept package

After setting `OPENAI_API_KEY` and applying migrations:

```powershell
python -m app.cli.run_product `
  artifacts\{phase3-workflow-id}\concept-package.json
```

The JSON input is validated as a complete `ConceptPackage` before any workflow or
file is created. Existing product versions and approved directories are never
overwritten. Quality review and bounded repair run automatically.

## Phase 5 quality and revision workflow

Before an LLM reviewer is called, normal Python code verifies:

- the exact required file set and safe basenames;
- non-empty files within the configured byte limit;
- readable PDFs with at least one page;
- a readable CSV with the exact planned columns;
- a valid ZIP with no unsafe paths, corruption, omissions, or byte mismatches; and
- manifest identity, version, filenames, MIME data, sizes, and checksums.

A deterministic gate then applies the reviewer result. Approval requires all file
checks to pass, an overall score at or above the configured threshold, no critical
review issue, and reviewer approval of every declared product file. The application,
not the model, makes the final gate decision.

When repair is requested, the Content Builder receives the previous content and the
reviewer's required changes. The small MVP bundle is regenerated in full as the next
immutable version, validated again, and independently reviewed again. At most two
revisions are allowed, producing no more than `v1`, `v2`, and `v3`. Full regeneration
prevents a package from accidentally mixing files from different versions.

On approval, the winning version's manifest and ZIP are copied byte-for-byte to the
`approved/` directory. All artifacts for that version are marked approved, and the
workflow stores the final review, gate result, approved version, and complete review
history in persisted metadata.

## Runtime architecture

- `Agent` defines the async typed execution contract.
- `AgentRegistry` resolves agent names without coordinator condition chains.
- `AgentResult` validates all fields that control handoffs, retries, and completion.
- `Coordinator` owns state transitions, retry limits, loop guards, and cost limits.
- `workflow_runs`, `tasks`, `agent_runs`, and `artifacts` preserve execution and file
  provenance.
- `LLMClient` isolates providers; `OpenAILLMClient` implements validated Responses API
  structured output without coupling agents to that provider.
- Deterministic scoring, file generation, package validation, threshold enforcement,
  version limits, and approval freezing remain outside model control.

The MVP worker is deliberately in-process. It claims each pending task with a
conditional database update before execution. A task already marked `running` is
not executed again.

## State transitions

```text
Workflow: pending -> running -> completed
                            \-> failed
             pending/running -> cancelled

Task: pending -> running -> completed
                 |   |
                 |   \-> failed
                 \-> pending (bounded retry)
```

Cancellation and configured limits are enforced by application code, not agent
output.

## Database and migrations

```powershell
alembic upgrade head
alembic current
```

- `0001` initializes Alembic without premature business tables.
- `0002` creates `workflow_runs`, `tasks`, and `agent_runs`.
- `0003` creates checksum-bearing artifact records linked to workflows and tasks.

Create a future migration with:

```powershell
alembic revision --autogenerate -m "describe change"
```

## Tests and quality checks

```powershell
pytest
ruff check .
mypy app
```

Tests use queued, schema-validated mock responses and never make a live OpenAI
request. Phase 5 coverage includes deterministic validation, missing files, corrupt
ZIPs, malformed CSV, manifest mismatches, reviewer pass/revise/reject, application
thresholds, critical issues, maximum revisions, immutable version preservation, final
approval, downloads, overwrite refusal, and byte-for-byte reproducibility. Phase 6
adds workflow-input, summary/progress, retry, API-client, view-model, file-download,
failed-run, cancellation, and backend-unavailable coverage.
Phase 7 adds production configuration, authentication, PostgreSQL URL compatibility,
worker polling, stale-task recovery, active-workflow, daily-cost, token, artifact
storage, and persistent usage tests.

## Docker

```powershell
Copy-Item .env.example .env
docker compose up --build
```

Compose starts the API on port 8000 and the Streamlit UI on port 8501 from the same
Python 3.12 image. The API applies migrations before startup; `data` and `artifacts`
are mounted for persistence.

```powershell
docker compose down
```

## Production deployment

The production target is Render and is defined in `render.yaml`. It provisions two
small web services (API/worker and Streamlit), managed PostgreSQL, and a persistent
artifact disk. Deployment creates paid resources and therefore must be applied by an
authorized account owner after reviewing current Render pricing.

See [the production runbook](docs/production-deployment.md) for architecture,
required secrets, deployment, migrations, rollback, backup/restore, logs, restart
recovery, cost controls, and the end-to-end verification command.

For a local PostgreSQL production rehearsal, use `compose.production.yml` after
setting `POSTGRES_PASSWORD`, `FORGE_API_KEY`, and `FORGE_UI_PASSWORD`.

## Repository structure

```text
.
├── app/
│   ├── agents/        # Agent contracts and workflow agents
│   ├── api/           # System, workflow, and artifact routes
│   ├── core/          # Configuration, logging, middleware, errors
│   ├── db/            # SQLAlchemy base and sessions
│   ├── llm/           # Provider-neutral and OpenAI clients
│   ├── models/        # Runtime and artifact persistence models
│   ├── schemas/       # Typed agent, product, and API contracts
│   ├── services/      # Coordinator and deterministic generators
│   └── main.py
├── prompts/            # Versioned Phase 3 through 5 instructions
├── migrations/
├── tests/
├── data/
├── artifacts/
├── scripts/
├── .env.example
├── alembic.ini
├── Dockerfile
├── docker-compose.yml
└── pyproject.toml
```

## Current limitations

- Production execution intentionally uses one embedded worker in one API instance;
  horizontal scaling requires object storage and stronger distributed claiming.
- Cancellation is observed between tasks; it does not forcibly interrupt an agent
  already executing.
- A stale task interrupted by restart is reclaimed within its existing attempt bound;
  an external model call itself cannot resume from the interruption point.
- Cost tracking depends on provider usage estimates; the current raw HTTP adapter
  does not yet map response usage into `agent_runs`.
- Market research does not browse the web in Phase 3. Source notes must distinguish
  evidence, inference, and assumptions, but currentness depends on the selected
  model and supplied context.
- Phase 5 deliberately reviews one narrow bundle shape: one CSV tracker, two PDFs,
  one Markdown listing, one manifest, and one ZIP.
- Each revision regenerates the complete small bundle; affected-file-only generation
  is deferred until there is a product type large enough to justify that complexity.
- The Start Run screen exposes opportunity discovery and the deterministic runtime
  test. Product generation still starts through the API because it requires a full,
  approved concept package as input.
- Retry is intentionally limited to a workflow whose current persisted task failed;
  guardrail failures without a failed task remain diagnostic-only.
- The UI refreshes on demand rather than polling continuously.
- Human approval and marketplace publishing are deferred to later phases.
