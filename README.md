# Reviewbot — Automated GitHub PR Review & Code Intelligence

Reviewbot processes GitHub pull requests asynchronously, looks for concrete problems with Python static analysis and a configurable LLM, retrieves related repository context, and submits validated inline review comments. A dashboard shows review history, findings, usage and developer feedback. The local demo includes 12 synthetic PRs and works without GitHub or model credentials.

## Architecture

```mermaid
flowchart LR
  A[GitHub App] -->|HMAC webhook| B[FastAPI]
  B --> D[(PostgreSQL)]
  D --> E[Celery dispatcher]
  E --> F[(Redis)]
  F --> G[Review worker]
  G --> H[Exact PR diff and repo files]
  H --> I[Python AST security rules]
  H --> J[Code chunks and hybrid retrieval]
  I --> K[Structured LLM review]
  J --> K
  K --> L[Validation and deduplication]
  L --> A
  L --> D
  D --> M[Dashboard and metrics]
```

The signed webhook transaction records both the delivery and a pending review job. Celery dispatches work via Redis; PostgreSQL claims and leases make processing repeatable and prevent concurrent reviews of an identical revision. GitHub review markers reconcile uncertain publishing results. The service checks the current revision before posting and validates comments against added diff lines.

## Quick demo on Windows

Open PowerShell in this folder and run:

```powershell
.\start-demo.ps1
```

The script installs dependencies into `.venv`, seeds `demo.db` using the actual review pipeline with a simulated GitHub client, and starts a local dashboard. Open [http://127.0.0.1:8000](http://127.0.0.1:8000) and enter the demo dashboard token printed in the terminal. Stop the server with Ctrl+C.

## Run tests and evaluation

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m app.evaluate --output evaluation-baseline.json
```

`evaluation-baseline.json` records the results on the built-in synthetic dataset, including finding precision and recall, false positives per PR, clean-case false-positive rate, p50/p95 latency, and token/cost totals. The sample dataset is intentionally small and covers the known static rules. It should be expanded using independently labeled, real-world PRs before making general accuracy claims. Add `--use-model` to measure the configured LLM and semantic retrieval on the same cases.

The same 12-case synthetic benchmark was run against real Gemini generation and embeddings. The results are saved in `evaluation-gemini.json`.

| Metric | Static baseline | Static + Gemini Flash-Lite |
|---|---:|---:|
| Completed cases | 12/12 | 12/12 |
| Finding precision | 100% | 85.7% |
| Recall (six seeded security issues) | 100% | 100% |
| Clean-PR false-positive rate | 0/6 | 1/6 |
| Estimated model cost | $0 | $0 (free-tier configuration) |

The live [synthetic PR test](https://github.com/HarshaNaidu11/reviewbot-test/pull/1) demonstrates a separate correctness finding from Gemini alongside a static security finding, both published as inline comments. The benchmark results are limited to the labeled synthetic cases.

## Production-style Docker deployment

Start Docker Desktop. In PowerShell from the project directory, copy the configuration template:

```powershell
Copy-Item .env.example .env
```

Edit `.env` and set strong, unique values for `GITHUB_WEBHOOK_SECRET`, `DASHBOARD_TOKEN`, and a URL-safe PostgreSQL password. Configure GitHub and the model as described below. Then run:

```powershell
docker compose up --build -d
docker compose ps
docker compose logs -f api worker beat
```

Compose runs PostgreSQL with pgvector, Redis, Alembic migrations, FastAPI, Celery workers and a periodic dispatcher. The database and broker aren't exposed to the host. The API is bound to localhost port 8000 by default. If that port is occupied, set `PORT=8001` in `.env`. `docker compose down` stops the services while preserving the database volumes.

## Connect a real GitHub App

1. Create a dedicated test repository and register a GitHub App under GitHub Settings → Developer settings → GitHub Apps.
2. Start the API and expose `/webhooks/github` using a trusted HTTPS tunnel or deployed HTTPS service. For a dedicated development repository containing synthetic data, GitHub's [Smee webhook forwarding quickstart](https://docs.github.com/en/apps/creating-github-apps/writing-code-for-a-github-app/quickstart) also works. Create a channel, keep its address private and run `npx --yes --package=smee-client smee --url YOUR_CHANNEL_URL --path /webhooks/github --port 8001` if your local API uses port 8001. Enter the tunnel endpoint or Smee channel URL as the App webhook URL and enter the same value of `GITHUB_WEBHOOK_SECRET` from `.env`.
3. Set repository permission **Contents → Read-only** and **Pull requests → Read and write**. Subscribe to **Pull request** events. Install the App only on the test repository initially.
4. Save the App ID in `GITHUB_APP_ID` and generate its private key. Copy the `.pem` into `secrets/github-app.pem`. The Compose worker mounts this path read-only and uses `/run/keys/github-app.pem` inside its container. For local workers set `GITHUB_PRIVATE_KEY_PATH=secrets/github-app.pem`. Never commit the private key or `.env`.
5. Keep `PUBLISH_REVIEWS=false` for the first PR. The worker stores findings for inspection in the dashboard. Once the findings are correct, set `PUBLISH_REVIEWS=true`, run `docker compose up -d --force-recreate worker`, and push a new PR commit to trigger a live inline review.

For local Docker deployment with the Smee development channel, set `SMEE_PROXY_URL` in `.env`. Stop any standalone Smee client and local worker for the same GitHub App before starting the containerized forwarder, so only one deployment receives and processes each event. Start the complete stack with:

```powershell
docker compose --profile live up --build -d --wait
docker compose --profile live ps
```

The `live` profile includes the webhook forwarder and sends deliveries directly to the API over the Compose network. Use `PORT=8002` if a local development server is already occupying port 8000.

## Verified deployment

The local Windows Docker Desktop deployment completed an actual GitHub review on [test PR #2](https://github.com/HarshaNaidu11/reviewbot-test/pull/2). The signed webhook was forwarded to the container API, the Redis/Celery worker processed it on its first attempt, and the resulting two inline GitHub comments reported the deliberately injected shell-command vulnerability and division-by-zero bug.

The PostgreSQL database retained the previous live review during the cutover and stored seven 3,072-dimensional vectors, including chunks from the separate `validation.py` helper. Replaying the recorded delivery returned `already_accepted` without an additional review. Feedback for the four confirmed synthetic defects persisted through the authenticated dashboard API. The Docker smoke-test workflow independently verifies PostgreSQL, webhook signatures, deduplication and Celery dispatch on a Linux runner.

For this local deployment the dashboard is served at [http://127.0.0.1:8002/](http://127.0.0.1:8002/). Retrieve your dashboard token from your local `.env` file.

The optional `GITHUB_TOKEN` is intended for local testing with a suitably scoped fine-grained token. The GitHub App is the preferred production integration.

## Connect an AI model

The example environment is configured for Google's native Gemini API. Create a key in [Google AI Studio](https://aistudio.google.com/apikey) and set `GEMINI_API_KEY` locally in `.env`. The preset uses Gemini 3.5 Flash-Lite for reviews and Gemini Embedding 001 for semantic retrieval. Both have a free-tier option subject to eligibility and quotas. See [official pricing](https://aistudio.google.com/docs/pricing). Use a free-tier project and synthetic code while developing, since Google may use free-tier content to improve its products. The API reports generation token usage, while the tested embedding endpoint omits token metadata.

You can also configure another OpenAI-compatible service, using its base URL, `LLM_API_KEY`, chat and embedding model identifiers. For accurate cost tracking, set the three per-million-token price variables in `.env`. Clear `LLM_MODEL` and `EMBEDDING_MODEL` for static-only operation with lexical retrieval. Providing an embedding model enables hybrid ranking using cosine similarity and lexical rank fusion. Providing a chat model enables structured LLM-generated findings.

Repository context is bounded to a limited number of source files per review, chunked by symbols or line ranges and persisted against the installation, repository and exact commit. The scorer uses a bounded shortlist, with embeddings saved in pgvector on PostgreSQL. Private repository source can be sent to the configured model service when its integration is enabled. Use a provider appropriate for the repository's data requirements.

## Local development without Docker

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Set the required secrets and service configuration in `.env`. In two terminals run these commands:

```powershell
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:create_app --factory --env-file .env
```

```powershell
.\.venv\Scripts\python.exe -m app.local_worker
```

SQLite and a polling worker are suitable for development. Use Compose for the production-style Celery/Redis/PostgreSQL deployment.

## API

| Endpoint | Behavior |
|---|---|
| `POST /webhooks/github` | Validates GitHub HMAC, accepts new PR revisions, deduplicates deliveries |
| `GET /health` | Database readiness |
| `GET /api/reviews` | Recent review jobs |
| `GET /api/reviews/{job_id}` | Findings, timing and token metrics |
| `POST /api/findings/{id}/feedback` | Store true-positive or false-positive disposition |
| `GET /api/stats` | Portfolio and review metrics |
| `GET /metrics` | Prometheus-compatible job and usage gauges |

The dashboard, API data and metrics use a bearer dashboard token. The dashboard is available at `/` and OpenAPI documentation at `/docs`.

## Source tree

```text
app/
  main.py          Webhook API and dashboard endpoints
  jobs.py          Review lifecycle, claims and retries
  tasks.py         Celery dispatch and distributed rate limiting
  github.py        GitHub App auth and review API
  analysis.py      Unified diff and Python AST findings
  retrieval.py     Revision-scoped chunking and hybrid retrieval
  llm.py           JSON findings and token tracking
  models.py        Tables and constraints
  demo.py          Synthetic PR fixtures and demo
  evaluate.py      Repeatable precision, recall and cost evaluation
  dashboard.html  Browser dashboard
migrations/       Versioned database schema
tests/            Integration and API-contract tests
compose.yaml      Container deployment
```

GitHub references: [Webhook signature validation](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries), [App JWT authentication](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-json-web-token-jwt-for-a-github-app), and [Pull request reviews](https://docs.github.com/en/rest/pulls/reviews).
