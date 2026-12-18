# Reviewbot — project engineering journal

This document records the first portfolio project from selection and planning through implementation, live integration, evaluation, deployment and verification. It explains the major engineering decisions, their rationale, the problems encountered, the fixes that worked, and the final operating behavior. The timeline uses verified milestones in their original sequence. Source files and Git commits are the authoritative implementation record.

- **Project:** Automated GitHub Pull Request Review and Code Intelligence Bot (Reviewbot)
- **Author's goal:** demonstrate both software development engineering and AI engineering skills in an end-to-end working project.
- **Source repository:** [github-pr-review-bot](https://github.com/HarshaNaidu11/github-pr-review-bot) (private)
- **Live integration repository:** [reviewbot-test](https://github.com/HarshaNaidu11/reviewbot-test) (private, synthetic test code)
- **Local source directory:** `C:\Users\nhars\Downloads\github-pr-review-bot`
- **Verified deployment:** local Docker Desktop with a live GitHub webhook connection
- **Dashboard:** [http://127.0.0.1:8002/](http://127.0.0.1:8002/)

## 1. Project selection and objective

Three projects were originally considered for an SDE and AI engineering portfolio. The PR review bot offered the strongest combination of backend engineering and applied AI, the production RAG service emphasized production AI infrastructure, and the research paper search engine emphasized search, data engineering and citation-backed retrieval. The student selected the PR review bot first and the production RAG service second. The initial six-week estimate was compressed by the student's request to deliver the working product as quickly as possible.

The goal was to build a service that receives real GitHub PR events, handles background work reliably, reads the actual changed code with appropriate access permissions, combines static checks and LLM reasoning with repository context, publishes specific comments on the changed lines, and measures accuracy, latency and model usage. The application also needed to remain reproducible from a private GitHub repository and run locally through Docker without requiring paid hosting.

The portfolio value comes from showing a complete system in operation. The implementation includes HTTP APIs, external API authentication, event-driven processing, SQL schema design and transactions, distributed job coordination, retry behavior, security boundaries, source parsing, embeddings, structured AI results, feedback, evaluation, CI and deployment. A real GitHub pull request with an inline review makes the result demonstrable independently of the dashboard.

## 2. Technology selection

| Layer | Implemented technology | Reason for choosing it |
|---|---|---|
| Language | Python, with Python 3.12 in containers and CI | Mature backend and AI libraries and direct access to Python's abstract syntax tree (AST). |
| API | FastAPI, Uvicorn, Pydantic | Typed input validation, OpenAPI docs, straightforward HTTP endpoints and easy integration testing. |
| Database | PostgreSQL 16, SQLAlchemy 2, Alembic | Transactions, uniqueness constraints, durable job state and schema migrations. |
| Development database | SQLite | Fast bootstrap on Windows while Docker was unavailable. The ORM kept the data model portable. |
| Vector storage | pgvector | Persists code embeddings alongside relational metadata and enables revision-scoped reuse. |
| Async work | Celery worker and Celery Beat | Separates HTTP response time from model/API processing and provides scheduled dispatch. |
| Broker / coordination | Redis 7 | Celery transport, dispatch deduplication and per-installation rate limiting. |
| Static analysis | Python AST and unified diff parsing | Deterministic, explainable checks with exact source line numbers and lightweight dependencies. |
| AI | Gemini 3.5 Flash-Lite and Gemini Embedding 001 | Student requested Gemini because of its eligible free tier. Supports structured generation and 3,072-dimensional embeddings. |
| AI compatibility | OpenAI-compatible HTTP adapter | Keeps another provider configurable through environment settings. |
| GitHub integration | GitHub App, REST API, RSA-signed JWT, installation access tokens | Scoped authentication and support for inline code review comments. |
| Webhook forwarding | Smee and its Node.js client | Allows GitHub to deliver test webhooks to the local deployment without paying for a public server. |
| UI | FastAPI-served HTML, CSS and JavaScript | A functional dashboard shipped with the API and requires no separate frontend build or deployment. |
| Monitoring | Job statistics, structured review records, Prometheus-compatible metrics | Makes review status, token use, timing and failures observable. |
| Deployment | Docker Desktop, WSL 2, Docker Compose | Reproducible Linux services on Windows, service health checks and persistent database volumes. |
| CI | GitHub Actions | Repeatable unit/integration tests, benchmark artifact and Linux container smoke test on pushes. |

The original plan also included Next.js, Semgrep, Ruff, Bandit and a broader evaluation dataset. The shipped first version uses an integrated dashboard and focused AST checks, which shortened the path to a fully exercised product. The native Gemini integration was added after validating the initial compatibility API behavior. These choices keep the code small enough for a student to understand and explain end to end.

## 3. Final architecture

```mermaid
flowchart LR
    GH[GitHub App and test PRs] -->|signed webhook| S[Smee channel]
    S --> WF[Container webhook forwarder]
    WF -->|HTTP on Compose network| API[FastAPI webhook API]
    API -->|transaction| DB[(PostgreSQL + pgvector)]
    B[Celery Beat dispatcher] -->|find eligible jobs| DB
    B --> R[(Redis broker and rate limiter)]
    R --> W[Celery review worker]
    W -->|claim, evidence, status| DB
    W -->|installation token and exact revision| GH
    W --> D[Unified diff and AST analysis]
    W --> C[Code chunk retrieval]
    C --> DB
    C --> E[Gemini embeddings]
    D --> L[Gemini structured review]
    C --> L
    L --> V[Validation and deduplication]
    D --> V
    V --> W
    W -->|inline review| GH
    UI[Browser dashboard] --> API
    API -->|history, feedback, metrics| DB
```

The API accepts and persists events. The worker performs the expensive external GitHub and AI calls. PostgreSQL is the durable authority for the lifecycle of each review. Redis handles short-lived dispatch coordination and task transport. The dashboard accesses stored results through authenticated endpoints. The migration service initializes the database before the API and workers start.

### 3.1 What happens during one actual PR review

```mermaid
sequenceDiagram
    participant G as GitHub
    participant A as FastAPI
    participant P as PostgreSQL
    participant C as Celery dispatcher / Redis
    participant W as Worker
    participant M as Gemini
    G->>A: Signed pull_request event via Smee
    A->>A: Verify HMAC and validate event
    A->>P: Insert delivery and pending review atomically
    A-->>G: 202 accepted
    C->>P: Find eligible pending/retry jobs
    C->>W: Dispatch job via Redis
    W->>P: Atomically claim job and acquire lease
    W->>G: Authenticate and check PR revision
    W->>G: Fetch diff and repository source at head SHA
    W->>W: Parse changed lines and run static analysis
    W->>M: Embed query and selected code chunks
    M-->>W: Vectors
    W->>W: Rank context and build bounded prompt
    W->>M: Generate structured review findings
    M-->>W: JSON and token usage
    W->>W: Validate, deduplicate and cap findings
    W->>P: Persist findings and analysis usage
    W->>G: Recheck head/base and existing review marker
    W->>G: Post COMMENT review with inline findings
    G-->>W: Review ID
    W->>P: Mark completed and store GitHub review ID
```

### 3.2 Persistence model

| Table | Responsibility |
|---|---|
| `webhook_deliveries` | Tracks GitHub delivery identifiers and associated jobs for idempotent acceptance. |
| `review_jobs` | Tracks installation, repository, PR, head/base revision, status, attempts, lease, publication, timing, usage, errors and result counts. |
| `findings` | Stores individual validated issues, source, severity, evidence, suggestion, a fingerprint and optional human feedback. |
| `code_chunks` | Stores revision-scoped source chunks, path/line metadata, embedding model and vector. |

The unique review identity is the combination of installation ID, repository ID, PR number, head SHA and base SHA. Repeated webhook delivery of the same revision should return the existing job. A new commit or changed base identifies a new review revision. SQLAlchemy models define the constraints and Alembic migrations apply the schema in order. Migration `993e2d5b15dd` establishes the database schema and vector extension, and `7c18eaa2f731` adds persisted finding evidence.

## 4. Chronological development record

### Milestone 1 — roadmap and project bootstrap

The first implementation was created in the working area and organized as a Python backend project. At the student's direction, the main project was placed in `Downloads\github-pr-review-bot`. A standalone Git repository was initialized in that folder. A local virtual environment was created and the dependencies installed. The default API exposed health and webhook endpoints. The initial development build used SQLite and a durable pending-job table so progress could continue even before the final infrastructure was available.

The first milestone verified the core webhook behavior with seven tests. The implementation then expanded into the GitHub client, code analysis, retrieval, worker pipeline, dashboard, evaluation and container deployment. A credential-free demo was built using a simulated GitHub client and synthetic PRs. This allowed the UI, pipeline and evaluation to be exercised before the live integration was configured.

### Milestone 2 — async processing and database durability

The webhook request was separated from asynchronous processing to avoid waiting for API calls or LLM responses inside the GitHub request. Delivery acceptance and job creation were placed in a database transaction. Revision-level uniqueness prevented duplicate work when GitHub sends a new delivery for an already-seen revision. The database-backed dispatcher and worker lease were introduced to recover work following a worker failure or process restart.

Celery and Redis were added for the Docker deployment. The local polling worker remained available for development without a broker. The persistence model supported saved findings, feedback, usage and embeddings, and Alembic managed schema upgrades. This also made moving the early SQLite history to PostgreSQL practical.

### Milestone 3 — code intelligence and review pipeline

The worker was implemented to fetch PR metadata and changed files, validate the exact revision and obtain relevant source files using the GitHub APIs. Unified diff parsing mapped added lines to their correct new-file line numbers. Static AST checks were applied to Python code as a predictable baseline. The retrieval module split source into chunks and combined lexical and embedding signals to retrieve useful context. The LLM was instructed to return structured findings, which were validated against the changed code before being saved or published.

The project added an evaluation runner with intentionally vulnerable and clean synthetic PRs. It measures finding-level precision and recall, false-positive rates, review timing, tokens and estimated cost. The dashboard exposed recent jobs, their details and feedback. This provides a way to measure the effect of combining static checks with an AI model instead of relying solely on examples of good reviews.

### Milestone 4 — private GitHub repositories and App registration

The student requested a dedicated test repository and GitHub App. `HarshaNaidu11/reviewbot-test` was used for controlled test PRs. The student authenticated with GitHub in the browser and completed the account verification step. An App named `HarshaNaidu11 Reviewbot` was registered as private to the account.

Explicit permission was granted for the App to read repository contents and read/write pull requests, with installation restricted to the test repository. GitHub requires metadata access for Apps. The App was subscribed to pull request events, and the webhook address was set to a Smee development channel. The same generated webhook secret was configured locally and in GitHub. Source code and evaluation artifacts were uploaded separately into the private repository `HarshaNaidu11/github-pr-review-bot` after the student approved its creation.

The App's private key initially could not be located after generating it in GitHub. The student generated another key through GitHub in the normal browser, and the downloaded PEM file was placed under `secrets/github-app.pem`. The working installation credentials then authenticated successfully. The earlier key download was unavailable, and the notes do not assert its subsequent revocation. The local environment and keys were excluded from version control. The actual secret values are held only in the local configuration and the appropriate service settings.

### Milestone 5 — Gemini integration and provider debugging

The student chose the Gemini API because of its free-tier option. The student entered the Gemini API key in the local `.env` file. The initial model configuration used Gemini's OpenAI-compatible interface with a larger Flash model. Testing exposed two integration issues. The compatibility embedding response could omit its first index and token information, and the chat call timed out with the initial model setup.

The embedding adapter was made tolerant of missing indices when response order could be established, while still validating the resulting vector count and ordering. A native Google API path was implemented using `batchEmbedContents` and `generateContent`. Native requests use the API key header and request JSON generation. The configured review model became `gemini-3.5-flash-lite`, and the embedding model became `gemini-embedding-001`. The adapter retains a generic OpenAI-compatible path for other services.

The native API smoke test returned a synthetically seeded finding, reported 233 input and 137 output tokens, and returned two 3,072-dimensional vectors. Tests were added for the provider response contract. Gemini generation usage includes reported candidate and reasoning-token usage when supplied, and embedding usage is recorded as zero when the response omits it. The model prices are configurable, with zero used for the local free-tier configuration. Free-tier eligibility and quotas depend on the student's Google project. Synthetic repositories were chosen because free-tier processing may involve provider use of submitted content.

### Milestone 6 — first real GitHub review before Docker was available

The local development worker and API were used to verify the external integration while the Docker issue was being diagnosed. The API used port 8001 for the live integration. A standalone Smee client forwarded signed GitHub events to the local endpoint. The first test pull request added a small calculator file containing deliberately unsafe code.

The signed event resulted in a real review on [test PR #1](https://github.com/HarshaNaidu11/reviewbot-test/pull/1). The worker detected unsafe `eval` at line 2 through static analysis and division by zero at line 5 through Gemini. Both were posted inline. GitHub review ID `6406460236` was recorded, the worker completed on its first attempt, and the AI reported 455 input and 133 output tokens. This milestone proved that the webhook, GitHub App authentication, source retrieval, model integration, validation and publication worked with external services.

- [Unsafe eval inline comment](https://github.com/HarshaNaidu11/reviewbot-test/pull/1#discussion_r4974301736)
- [Division-by-zero inline comment](https://github.com/HarshaNaidu11/reviewbot-test/pull/1#discussion_r4974301740)

### Milestone 7 — Docker Desktop and WSL repair

Docker failed to start on the Windows 11 host because the WSL installation was damaged. WSL 2.7.3 was registered as an installed component, but its service executable at `C:\Program Files\WSL\wslservice.exe` was missing. `wsl --version` reported that the system could not find the path specified. The Windows hypervisor was detected, which helped narrow the problem to the WSL installation rather than missing hardware virtualization.

An initial attempt to upgrade the official Microsoft WSL package with Winget encountered administrator requirements. One elevation prompt was canceled. The student explicitly authorized a retry and agreed to approve the Windows UAC prompt. The official Microsoft WSL 3.0.5 x64 MSI was downloaded, its checksum and Microsoft Authenticode signature were verified, and it was installed through an elevated Windows Installer process with diagnostic logging. The installer completed successfully.

`wsl --version` then reported WSL 3.0.5.0 and kernel 6.18.58.1-1, and `WSLService` was running. Docker Desktop initially remained stuck in an old process state. A normal restart and graceful stop failed to finish within their timeouts. The Docker Desktop command-line manager was used to force-stop the unresponsive instance and start a fresh instance. Docker Engine 29.8.0 then responded successfully with Linux containers.

No manual Docker factory reset was performed. The WSL distribution listing after the repair contained `docker-desktop`. The previous Ubuntu distribution entry was not seen in the new listing or common disk locations checked at that time. Its previous availability could not be established. The project deployment required Docker's functioning WSL backend, which was independently verified.

### Milestone 8 — full Docker deployment and preservation of history

The student selected local Docker deployment with live GitHub webhook forwarding as the free deployment destination. Compose uses the Python 3.12 application image, PostgreSQL 16 with pgvector, Redis 7, a one-shot Alembic migration service, FastAPI, Celery worker, Celery Beat and the optional Smee forwarding sidecar. The API listens on localhost port 8002 because earlier development services had used other ports. The deployment configuration provides persistent PostgreSQL and Redis volumes and makes the GitHub PEM available to the worker through a read-only mount.

The stack was built and started. Database readiness, Redis connectivity, API health, Celery worker responsiveness and completed schema migrations were checked. The previous local SQLite database contained the first live review. It was copied into the PostgreSQL environment and imported transactionally before the live forwarding switch. The import preserved one review job, two findings, one recorded webhook delivery and two code chunks, with no duplicate history. Temporary database copies inside the container were removed after the import.

The standalone live worker, API and Smee client were stopped when the container deployment was ready. The containerized Smee forwarder was enabled using the `live` Compose profile, so the GitHub channel continued to deliver events to the container API without changing the public webhook address. Its internal destination is `http://api:8000/webhooks/github`. This cutover kept existing review history and established a single active processing deployment.

### Milestone 9 — second real GitHub review, this time entirely through Docker

A separate safe helper `validation.py` was added to the test repository's main branch so retrieval could be demonstrated across files. A synthetic branch introduced a vulnerable `submission.py` with an untrusted shell command and a division-by-zero error. This became [test PR #2](https://github.com/HarshaNaidu11/reviewbot-test/pull/2).

The GitHub event traveled through Smee into the container API, was stored in PostgreSQL, dispatched through Redis, and processed by the Celery worker. The worker fetched repository context, generated embeddings, ran static analysis, obtained Gemini findings and published the review. It completed on the first attempt in approximately 7.91 seconds with 815 input and 296 output tokens. GitHub review ID `6408424891` contained two inline comments.

- [Critical shell command injection, `submission.py` line 9](https://github.com/HarshaNaidu11/reviewbot-test/pull/2#discussion_r4975869016)
- [High-severity division by zero, `submission.py` line 13](https://github.com/HarshaNaidu11/reviewbot-test/pull/2#discussion_r4975869030)

Both published findings had the LLM source after the deduplication stage selected the higher-severity candidate for the overlapping security issue. The PostgreSQL database retained the first review and now contained two completed live reviews, four findings and seven 3,072-dimensional code vectors. These vectors included two chunks from `calculator.py`, three from `submission.py` and two from the separate `validation.py` helper. Replaying the recorded delivery for PR #2 returned `already_accepted` with the original job, and the review count remained two.

All four deliberately introduced defects were confirmed as true positives through the feedback API. Feedback persisted in PostgreSQL and the dashboard reflected the stored results. This demonstrated live review publication, restart-safe persistence, semantic retrieval storage, replay handling and human feedback in the final container deployment.

### Milestone 10 — tests, CI, evaluation and source publication

The automated suite reached 16 passing tests. The 12-case static benchmark and the same benchmark with live Gemini generation and embeddings were saved as JSON reports. GitHub Actions ran the tests and static benchmark, validated Compose configuration, uploaded an evaluation artifact and independently ran a Linux container smoke test. The last verified implementation CI run passed. The source, containerized webhook forwarding, Gemini evaluation and verified deployment instructions were committed to `main` and pushed to the private source repository. This project journal follows those implementation commits at the student's request.

## 5. How each subsystem works

### 5.1 Webhook intake

`app/main.py` and `app/webhooks.py` implement the intake. The API reads the raw payload and computes HMAC-SHA256 using `GITHUB_WEBHOOK_SECRET`, comparing the expected signature with GitHub's `X-Hub-Signature-256` header. Verification uses the raw bytes because decoding and reserializing JSON can alter the signed representation. The signature check uses constant-time comparison. The service limits webhook payloads to 25 MiB and rejects malformed or invalidly signed requests.

The validated payload has positive IDs, expected repository naming and 40-character lowercase hexadecimal Git SHAs. The supported PR actions are `opened`, `reopened`, `synchronize`, and `ready_for_review`. Drafts and unsupported event types are ignored. GitHub's delivery ID and the unique PR revision jointly provide replay protection. A new accepted review returns HTTP 202, a previously accepted revision returns an existing job with HTTP 200, and ignored events return HTTP 200.

The endpoint places the accepted job in PostgreSQL in the same transaction as the delivery record. This makes acceptance independent of transient Redis connectivity. Subsequent dispatch is driven by the durable pending job.

### 5.2 Job processing and concurrency

`app/jobs.py` owns the state machine and claim/retry behavior. `app/tasks.py` defines Celery tasks and periodic dispatch. A job can be `pending`, `running`, `retry`, `completed`, `failed`, or `stale`. A worker claims an eligible record atomically, increments its attempt count, and creates a unique lease ID with a 15-minute expiry. The lease is used to ensure that stale workers cannot overwrite the work of a later owner. Terminal updates and analysis persistence are tied to this ownership.

The dispatcher runs every five seconds and selects up to 50 eligible jobs in creation order. A Redis `SET NX` key with a 90-second expiry suppresses redundant dispatch messages. A Redis Lua operation increments a per-installation counter with a 60-second expiry to enforce a fixed-window rate of ten review task starts per minute. Rate-limited work can be picked up again by the dispatcher. Celery is configured for two worker processes, prefetch of one, late acknowledgements and rejection on worker loss. The task time limit is 720 seconds and the Redis visibility timeout is 1,200 seconds. PostgreSQL stores final results, so a separate Celery results backend is unnecessary.

The maximum attempt count is four. Retryable transient failures use a delay that incorporates a server-provided retry hint and bounded exponential backoff. Expired running leases are eligible for recovery. After exhausting the attempt budget, the terminal status becomes failed with a recorded error. The worker verifies the current PR head, base, open state and draft status, and marks obsolete work stale.

Before publication, validated analysis is saved with its usage information. If an external publish request fails ambiguously, a later attempt can reuse the analysis instead of paying for another generation. This is important when a timeout happens after GitHub may already have accepted a comment.

### 5.3 GitHub App authentication and code retrieval

`app/github.py` constructs a short-lived RS256 GitHub App JWT from the App ID and PEM key, then exchanges it for an installation access token. This token applies to the App's installation and repository permissions. The app also supports a separately configured `GITHUB_TOKEN` for local testing, while the verified deployment uses the App authentication flow.

The worker fetches the current PR and its changed files, then retrieves bounded source context at the exact head commit. The allowed source extensions are Python, JavaScript and TypeScript variants (`.py`, `.js`, `.jsx`, `.ts`, `.tsx`). Static AST rules operate on Python. Repository context considers up to 40 files and analysis considers up to 20 changed files. Source blobs are bounded at 100,000 bytes. Common generated/dependency folders and hidden segments are excluded. The files API is paginated in bounded pages, and files without available patches or removed files are skipped for inline review analysis. Related source near the changed paths receives priority.

### 5.4 Unified diff and static analysis

`app/analysis.py` interprets unified diff hunk headers such as `@@ -old,count +new,count @@`. Context and added lines advance the new-file counter, deletion lines do not. Each added line maps to its line number on the right side of the diff. This mapping is used to establish whether a model or AST finding can be published at the exact requested position.

Python code is parsed into an AST. The implemented security rules recognize nonconstant `eval` and `exec`, dynamically constructed SQL passed to `execute` or `executemany`, and dynamically constructed shell commands passed to `subprocess` functions with `shell=True`. The analysis handles supported import aliases and several kinds of string construction such as f-strings, concatenation, formatting and percent-style formatting. It emits findings for candidate issue lines that were introduced by the PR.

The AST rules cover a deliberately narrow, explainable set of security issues. An LLM can detect additional semantic problems, such as a division by zero, which are outside the static rules. The combined pipeline benefits from deterministic evidence as well as broader model reasoning.

### 5.5 Codebase retrieval and embeddings

`app/retrieval.py` implements a bounded form of retrieval-augmented generation over the repository. It uses the changed patch as the query and constructs candidate chunks from relevant files. Python top-level functions and classes define natural chunk boundaries. Other source files can use 45-line windows. Files produce up to 50 chunks, and each chunk's text is bounded at 2,500 characters.

The first ranking stage compares lexical terms from the change with the candidate chunks. Counts are capped and the score is normalized by the square root of document token length. The lexical stage limits the semantic shortlist to 24 chunks. The query and uncached shortlist chunks are embedded in batches of up to 32. Embeddings are stored with installation, repository, exact head SHA, path, chunk start line and embedding model so reuse remains revision- and model-aware.

Cosine similarity measures semantic proximity between query and chunk vectors. Lexical and semantic rankings are combined through reciprocal rank fusion, adding `1 / (60 + lexical_rank)` and `1 / (60 + semantic_rank)`. Up to eight ranked chunks are included as context. Query text is bounded to 3,000 characters per patch and 12,000 characters total. The resulting approach reduces model calls, constrains token use and supports cross-file reasoning without sending the complete repository for every review.

The deployment uses pgvector for persistent vector values. The current implementation calculates scores in Python over the bounded shortlist. Search at the scale of a very large repository would benefit from additional indexing and retrieval evaluation.

### 5.6 Prompt construction and structured model findings

`app/llm.py` provides the model client, prompt building and response parsing. The model sees relevant changed code, retrieved snippets and static candidate evidence within approximate character budgets. The total configured prompt budget is 24,000 characters, with separate allocations for patches, context and existing static findings. The live configuration sets `MAX_OUTPUT_TOKENS=3000`.

The system prompt instructs the model to treat repository text as untrusted data and focus on actionable correctness, security, reliability and performance issues introduced by the PR. It requests structured finding objects containing path, line, category, severity, title, explanation, suggestion, evidence and confidence. JSON structure and field values are checked before a finding enters the publication pipeline.

The native Gemini provider sends generation and embedding requests to Google's API using the locally configured key. The model request returns usage data when available. The embedding response is validated for vector count, and generation findings are validated locally. Generic OpenAI-compatible requests are supported for configurable providers with matching contracts.

### 5.7 Finding validation, deduplication and publication

The review pipeline permits findings only for added lines with concrete source evidence. Model evidence must match source text, and confidence must meet the minimum threshold of 0.75. Findings are deduplicated by path, line and category, with selection based on severity, static-source preference for an otherwise similar candidate, and confidence. The final set is capped at five comments per review. A SHA-256 fingerprint derived from the finding location/category/title provides a stable identity for stored results.

Before sending a review, the worker checks that PR head and base still match the analyzed revision and extends the lease. The GitHub client searches for a review containing the marker `<!-- reviewbot:{job.id} -->`. This marker reconciles uncertain external request outcomes. If a previous attempt succeeded at GitHub but failed locally, the worker can record the existing review ID and finish without publishing another set of comments.

The GitHub review request uses `event=COMMENT`, the exact head commit ID, and inline comments with a path, line and `side=RIGHT`. The bot publishes advisory comments. Merging and code changes remain actions of human repository collaborators. Repository source is analyzed as data by the worker and is never executed by the review pipeline.

### 5.8 Dashboard, feedback and observability

`app/dashboard.html` is served by FastAPI at `/`. The browser uses the configured dashboard bearer token to query the API. The UI displays stored review history, states, findings, model usage and summary metrics. A reviewer can mark a finding as a true positive, a false positive or return it to the unreviewed state. This feedback is saved in the database. It is the starting point for later empirical improvement of the model prompts and rules.

| Endpoint | What it does |
|---|---|
| `GET /` | Loads the dashboard. |
| `GET /health` | Checks database readiness. |
| `POST /webhooks/github` | Validates signed events and creates or deduplicates jobs. |
| `GET /api/reviews` | Lists recent stored review jobs. |
| `GET /api/reviews/{job_id}` | Returns job details, findings, usage and timing. |
| `POST /api/findings/{finding_id}/feedback` | Stores `true_positive`, `false_positive`, or `unreviewed`. |
| `GET /api/stats` | Returns aggregate statistics. |
| `GET /metrics` | Returns Prometheus-compatible job and usage gauges. |
| `GET /docs` | Opens the API's generated OpenAPI documentation. |

The review-data, feedback and metrics endpoints are protected by the dashboard token. Health and webhook endpoints use their respective readiness and signature mechanisms. Logs are available from the running application and worker containers. A separate Grafana installation is outside the scope of this project.

## 6. Security and reliability decisions

| Decision | Engineering rationale |
|---|---|
| Private, dedicated test repository and restricted App installation | Limits the code and repository permissions exposed during integration tests. |
| Contents read-only and Pull requests read/write | The worker needs to analyze source and post reviews. |
| HMAC on raw webhook body | Verifies authenticity before accepting work. |
| Separate database record per revision and unique delivery identifier | Controls duplicated events and repeated review publication. |
| Database claim with expiring ownership lease | Coordinates workers and permits recovery after interrupted processing. |
| Fixed queue limits, retries, file and prompt caps | Controls latency, API quotas and the resource consumption of each review. |
| Exact immutable commit and final current-revision check | Prevents posting findings derived from an obsolete PR revision. |
| Persist analysis before publishing | Recovers from transient publication failure without unnecessarily repeating AI work. |
| Review marker reconciliation | Recovers safely from uncertain GitHub responses. |
| Added-line, source-evidence and confidence checks | Reduces unsupported comments and invalid GitHub line positions. |
| Human feedback and benchmark | Supports measurable improvement in precision and recall. |
| Read-only key mount and Git ignored local credentials | Keeps the PEM out of the repository and prevents modifications from the worker. |
| Loopback-only API and internal database/broker network | Limits local service exposure and avoids publishing the infrastructure ports. |
| Non-root application container and persistent volumes | Restricts container privileges and preserves records across normal restarts. |

## 7. Automated tests and evaluation

### 7.1 Test suite

The final implementation passed all 16 automated tests. Together they exercise the behavior below.

| Test | Coverage |
|---|---|
| `test_health` | Service readiness. |
| `test_signature_rejected` | Invalid webhook signature rejection. |
| `test_malformed_and_oversized_events` | Input validation and size limits. |
| `test_ignored_events_and_drafts` | Filtering unsupported events and draft PRs. |
| `test_accept_and_deduplicate` | Accepted event and replay handling. |
| `test_concurrent_deliveries` | Concurrent event intake. |
| `test_new_revision` | New head/base revision creates new work. |
| `test_claim_is_exclusive` | Exclusive job claim. |
| `test_git_diff_line_mapping` | Exact added-line mapping. |
| `test_static_pipeline_and_feedback` | Static pipeline, stored findings and review feedback. |
| `test_stale_revision` | Stale PR revision handling. |
| `test_github_app_installation_authentication` | RSA-backed JWT and installation access token contract. |
| `test_github_inline_review_contract` | GitHub inline comment request structure. |
| `test_reconcile_lost_publish_response` | Recovery after ambiguous publication response. |
| `test_model_and_embeddings_contract` | Compatible model and embedding interface handling. |
| `test_native_gemini_contract` | Native Gemini generation and embedding contracts. |

### 7.2 Evaluation methodology and dataset

`app/evaluate.py` runs a reproducible benchmark on the synthetic cases in `app/demo.py`. The dataset consists of 12 cases, six with labeled security defects and six clean cases. A true positive requires a finding with category `security` on the expected file and line. Remaining findings count as false positives, while missing expected lines count as false negatives. The evaluation records median and p95 execution latency along with reported token usage and estimated cost.

| Metric | Definition |
|---|---|
| Precision | `TP / (TP + FP)` |
| Recall | `TP / (TP + FN)` |
| False positives per PR | `FP / total cases` |
| Clean-PR false-positive rate | Clean cases with at least one wrong finding divided by clean cases. |
| p50 and p95 latency | Median and upper-tail review durations. |
| Estimated model cost | Reported tokens multiplied by the configured rates per million tokens, summed across input, output and embeddings. |

The 12 cases are unsafe eval, safe integer conversion, SQL injection, bound SQL parameters, shell injection, safe process invocation, dynamic exec, safe constant, aliased shell invocation, unchanged risky code, multiline SQL and a clean refactor. The benchmark includes clean negatives and an unchanged risk case to check whether the bot respects the PR's added lines.

### 7.3 Actual benchmark results

| Metric | Static baseline | Static + Gemini |
|---|---:|---:|
| Completed | 12/12 | 12/12 |
| True positives | 6 | 6 |
| False positives | 0 | 1 |
| False negatives | 0 | 0 |
| Precision | 100% | 85.71% |
| Recall | 100% | 100% |
| Clean-PR false-positive rate | 0/6 (0%) | 1/6 (16.67%) |
| False positives per PR | 0 | 0.0833 |
| Median latency | 907 ms | 2,814.5 ms |
| p95 latency | 958 ms | 3,759 ms |
| Estimated cost with configured rates | $0 | $0 |

The model produced an additional incorrect finding on the safe-constant case. Static analysis achieved perfect results on this small dataset because it was constructed around the implemented rules. The model demonstrated additional coverage in both live PRs by detecting division-by-zero issues. Those issues were deliberately seeded into the live integration PRs and were confirmed manually. Comparisons across a broader, independently labeled sample are needed to estimate generalization to unfamiliar repositories.

The two reproducible reports are [evaluation-baseline.json](../evaluation-baseline.json) and [evaluation-gemini.json](../evaluation-gemini.json). The free-tier estimate uses configurable zero prices. The native embedding endpoint tested during development did not return token counts, so an embedding usage value of zero represents unavailable usage metadata. Actual provider quotas, latency and billing may vary.

### 7.4 CI/CD

The GitHub Actions workflow checks the application on Python 3.12 and runs the unit/integration suite and static benchmark. It validates the Compose configuration and uploads the benchmark report as an artifact. A separate Linux runner container smoke job starts PostgreSQL, Redis, Alembic migrations, the API, Celery worker and Beat, seeds synthetic data, checks signed webhook acceptance and duplicate delivery behavior, and confirms that asynchronous dispatch reaches a terminal job state.

The smoke test deliberately runs without private GitHub installation credentials. It exercises the expected failure path when an artificial job reaches GitHub authentication. The two live test PRs independently exercised the actual external-service success path. The final verified implementation workflow run is [50272561457](https://github.com/HarshaNaidu11/github-pr-review-bot/actions/runs/50272561457), following earlier successful runs [50251199704](https://github.com/HarshaNaidu11/github-pr-review-bot/actions/runs/50251199704) and [50250610308](https://github.com/HarshaNaidu11/github-pr-review-bot/actions/runs/50250610308).

This workflow automatically tests commits. Local rollout uses Docker Compose on the student's computer.

## 8. Deployment and operations handbook

### 8.1 The deployed containers

| Compose service | Image or command | Role |
|---|---|---|
| `postgres` | `pgvector/pgvector:pg16` | Durable relational and vector storage. |
| `redis` | `redis:7-alpine`, append-only persistence | Broker, transient coordination and rate limiting. |
| `migrate` | Application image, `python -m alembic upgrade head` | One-shot schema initialization, expected to exit successfully. |
| `api` | Application image, Uvicorn | Webhook, dashboard and authenticated API. |
| `worker` | Celery worker, concurrency 2 | Processes background review jobs and calls external APIs. |
| `beat` | Celery Beat | Periodically dispatches database jobs. |
| `webhook-forwarder` | `node:22-alpine`, `smee-client@5.0.0` | Forwards the GitHub development webhook channel to the internal API. Enabled under profile `live`. |

The application image uses Python 3.12 slim and runs as an unprivileged `appuser`. The database and broker use named volumes. Application services wait for successful migrations and the appropriate storage dependencies. The API is mapped to `127.0.0.1:8002` in the verified local environment. The six long-running services were running and the one-shot migration service had exited with code zero at deployment verification. The Compose definition uses `restart: unless-stopped` for long-running services.

### 8.2 Environment configuration and secret locations

The configuration uses a local `.env` file. `.env.example` documents the variables with example values. All secrets must be set in the local file or equivalent deployment configuration. The values used by the working deployment are intentionally excluded from the journal and repository.

| Variable or file | Purpose |
|---|---|
| `GITHUB_WEBHOOK_SECRET` | Same shared signing secret as the App webhook configuration. |
| `GITHUB_APP_ID` | Numeric identifier from the GitHub App settings. |
| `secrets/github-app.pem` | Private App key downloaded from GitHub. |
| `GITHUB_PRIVATE_KEY_PATH` | Local key path, overridden by Compose worker to `/run/keys/github-app.pem`. |
| `GITHUB_TOKEN` | Optional alternative testing credential. |
| `PUBLISH_REVIEWS` | Enables actual GitHub inline review publication. The example defaults to false. |
| `GEMINI_API_KEY` | Key from Google AI Studio, entered locally by the student. |
| `LLM_API_KEY` | Optional explicit provider key, taking precedence over the Gemini environment key. |
| `LLM_BASE_URL` | Configurable provider endpoint; the bundled example points at Gemini. |
| `LLM_MODEL` | Generation model identifier, `gemini-3.5-flash-lite` in the verified configuration. |
| `EMBEDDING_MODEL` | Embedding model identifier, `gemini-embedding-001` in the verified configuration. |
| `MAX_OUTPUT_TOKENS` | Generation output budget, 3,000 for the verified deployment. |
| `LLM_INPUT_COST_PER_MILLION`, `LLM_OUTPUT_COST_PER_MILLION`, `EMBEDDING_COST_PER_MILLION` | Configured cost rates. |
| `POSTGRES_PASSWORD` | Database password for Compose. |
| `DATABASE_URL` | SQLAlchemy database connection, set by Compose for PostgreSQL. The local example defaults to SQLite. |
| `REDIS_URL` | Redis connection, set by Compose. |
| `DASHBOARD_TOKEN` | Bearer token for review-data, feedback and metrics APIs. |
| `SMEE_PROXY_URL` | Private webhook forwarding channel configured in GitHub and the sidecar. |
| `PORT` | Host API port, set to 8002 for the verified deployment. |

The `.gitignore` and `.dockerignore` protect local environment files, key material and development artifacts. The PEM is bind-mounted from `./secrets` as read-only. The actual webhook channel address should be treated as private. The source and test repositories are private. If the student clones the repository on another computer, those secrets must be supplied through the corresponding service settings and local configuration.

### 8.3 Start, inspect and stop the live stack

Open PowerShell in `C:\Users\nhars\Downloads\github-pr-review-bot`. Start Docker Desktop and check the engine and WSL first if necessary.

```powershell
wsl --version
docker version
docker compose --profile live up --build -d --wait
docker compose --profile live ps --all
```

Open the dashboard at [http://127.0.0.1:8002/](http://127.0.0.1:8002/) and enter the dashboard token from the local `.env`.

```powershell
Invoke-RestMethod http://127.0.0.1:8002/health
docker compose exec postgres pg_isready -U reviewbot -d reviewbot
docker compose exec redis redis-cli ping
docker compose exec worker celery -A app.tasks:celery inspect ping
docker compose --profile live logs -f api worker beat webhook-forwarder
```

`Ctrl+C` exits a log-follow operation. Stop the deployment with the command below. The named volumes persist unless a volume-removal option is explicitly supplied.

```powershell
docker compose --profile live down
```

The live webhook depends on the computer being online, Docker Desktop running, the forwarder connected, the installed App and the configured API key remaining valid. GitHub can redeliver events through its App delivery history after service interruption. A hosted persistent HTTPS endpoint and a server-based deployment would be separate deployment work.

### 8.4 Run the isolated credential-free demo and tests

```powershell
.\start-demo.ps1
```

The demo seeds `demo.db` with 12 synthetic reviews and starts a local dashboard on port 8000. It uses a simulated GitHub client and can be inspected without external credentials. The terminal prints the demo token. The full live deployment uses a different port and the PostgreSQL storage.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m app.evaluate --output evaluation-baseline.json
.\.venv\Scripts\python.exe -m app.evaluate --use-model --output evaluation-gemini.json
```

The last command requires the configured Gemini key and available provider quota.

### 8.5 Troubleshooting by observable symptoms

| Symptom | Check |
|---|---|
| Docker engine unavailable | Check Docker Desktop and `wsl --version`. The actual repair history is recorded in milestone 7. |
| Database inaccessible | Inspect `docker compose ps`, PostgreSQL health and migration logs. |
| Browser cannot open dashboard | Confirm the API is healthy, the configured host port and loopback address. |
| Dashboard responds but data is unauthorized | Use the token in the local `.env`. |
| GitHub reports an unsuccessful delivery | Check App delivery history, forwarder logs, API health and matching webhook secret. |
| Job remains pending | Check Beat, Redis and worker connectivity, then inspect worker logs. |
| GitHub authentication fails | Check App installation, permissions, App ID and correct PEM mount. |
| Findings appear in dashboard without GitHub comments | Confirm `PUBLISH_REVIEWS` is enabled and the worker has current configuration. |
| LLM requests fail | Check the configured provider, model identifier, API key and quota. |
| Duplicate event received | Inspect the existing job ID and recorded review status. The expected API response for a duplicate accepted event is `already_accepted`. |

## 9. Source map for learning the code

| File | Study topic |
|---|---|
| [`app/main.py`](../app/main.py) | FastAPI dependency injection, HTTP API, dashboard authorization and metrics. |
| [`app/webhooks.py`](../app/webhooks.py) | GitHub event schema and acceptance logic. |
| [`app/config.py`](../app/config.py) | Typed environment configuration and defaults. |
| [`app/database.py`](../app/database.py) | Database engine and sessions. |
| [`app/models.py`](../app/models.py) | SQLAlchemy persistence models, constraints and vector storage. |
| [`app/jobs.py`](../app/jobs.py) | Durable state transitions, claims, leases, retries and publication recovery. |
| [`app/tasks.py`](../app/tasks.py) | Celery scheduling, Redis rate limiting and asynchronous dispatch. |
| [`app/local_worker.py`](../app/local_worker.py) | Local polling mode for SQLite-based development. |
| [`app/github.py`](../app/github.py) | App JWT, installation tokens, GitHub REST API, source retrieval and reviews. |
| [`app/analysis.py`](../app/analysis.py) | Diff parsing, AST rules and finding validation. |
| [`app/retrieval.py`](../app/retrieval.py) | Chunking, lexical scoring, embeddings and rank fusion. |
| [`app/llm.py`](../app/llm.py) | AI provider adapters, structured generation, evidence and usage. |
| [`app/dashboard.html`](../app/dashboard.html) | Browser dashboard and review feedback interface. |
| [`app/demo.py`](../app/demo.py) | Simulated GitHub client and synthetic PR fixtures. |
| [`app/evaluate.py`](../app/evaluate.py) | Benchmark runner and scoring. |
| [`migrations`](../migrations) | Versioned schema evolution. |
| [`tests`](../tests) | Behavioral and external API-contract tests. |
| [`Dockerfile`](../Dockerfile) | Containerized application runtime. |
| [`compose.yaml`](../compose.yaml) | Application, storage, broker, worker, migration and forwarder orchestration. |
| [`.github/workflows`](../.github/workflows) | Automated testing and container smoke workflow. |
| [`requirements.txt`](../requirements.txt) | Python dependencies. |
| [`README.md`](../README.md) | Project introduction and quick start. |

Recommended learning order is `main.py` → `webhooks.py` → `models.py` → `jobs.py` → `tasks.py` → `github.py` → `analysis.py` → `retrieval.py` → `llm.py` → `evaluate.py` → `compose.yaml` → the tests. Follow a review job through the sequence diagram while reading the source.

## 10. Git history and final verification evidence

| Commit | Description |
|---|---|
| [`8167584`](https://github.com/HarshaNaidu11/github-pr-review-bot/commit/8167584) | Build automated GitHub PR review bot. |
| [`ee3704b`](https://github.com/HarshaNaidu11/github-pr-review-bot/commit/ee3704b) | Add containerized webhook forwarding and Gemini evaluation. |
| [`e9703df`](https://github.com/HarshaNaidu11/github-pr-review-bot/commit/e9703df) | Document verified local Docker deployment. |

The following results were observed by the end of implementation.

| Deliverable | Verification |
|---|---|
| Real GitHub App configured and installed | Two actual test PRs reviewed with inline comments by the dedicated App. |
| Live signed webhook | Events delivered through Smee to the service. |
| Asynchronous Docker review | PR #2 processed by the Redis/Celery worker on attempt one. |
| PostgreSQL and pgvector | Two completed real jobs, four findings, seven 3,072-dimensional vectors after migration and new review. |
| AI integration | Real Gemini generation, embedding vectors, generation token records and model findings published on PRs. |
| Duplicate handling | Replayed PR #2 delivery returned the existing job, retaining two completed live jobs. |
| Feedback | Four deliberately introduced defects manually confirmed as true positives, persisted through the API. |
| Container stack | Six running long-lived services and one successful migration service. |
| Tests | All 16 automated tests passed. |
| Evaluation | Both static and live Gemini benchmark runs completed all 12 cases. |
| GitHub Actions | Verified implementation CI run passed, including Linux container smoke test. |
| Code publication | The three implementation commits were pushed to the private repository's `main` branch. |

## 11. Scope and remaining engineering opportunities

Project 1 reached a complete end-to-end working deployment for the selected local setup and demonstration repository. The accuracy benchmark is intentionally small. The static rules cover specific Python security patterns, and the broader LLM review is subject to model variability. The current retrieval implementation uses a bounded lexical/semantic shortlist; it would need additional indexing, evaluation and performance work for very large codebases. The integrated dashboard covers review history, feedback and usage, and the metrics endpoint is ready for Prometheus-compatible scraping.

No independent high-volume load test or general real-world accuracy benchmark was completed. The actual deployment lives on the student's Windows computer with Smee development forwarding. Permanent public cloud hosting, production HTTPS ingress, organizational access controls and a larger labeled dataset are possible future additions if the product is expanded to a real multi-user service. The free-tier provider must be appropriate for the source-code privacy requirements of any repository added later.

The next portfolio project selected by the student is the production RAG service with evaluation and observability. It is a separate project, and this journal closes the documented implementation and verification milestones for Reviewbot.

## 12. Reference material

- [GitHub App webhook quickstart](https://docs.github.com/en/apps/creating-github-apps/writing-code-for-a-github-app/quickstart)
- [GitHub webhook signature validation](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries)
- [Generating a GitHub App JWT](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-json-web-token-jwt-for-a-github-app)
- [GitHub pull request reviews REST API](https://docs.github.com/en/rest/pulls/reviews)
- [Google AI Studio key management](https://aistudio.google.com/apikey)
- [Gemini API pricing and free-tier availability](https://aistudio.google.com/docs/pricing)
- [Project README and startup guide](../README.md)


## 13. Dashboard design update

The student requested a more polished and organized interface. The dashboard was redesigned with a light slate and teal palette, deep navy navigation, a readable system/Inter type stack, clear metric hierarchy, responsive review history and detail panels, a dedicated sign-in view and a persisted dark theme. Existing review filters, refresh, status, usage and feedback controls retain their API behavior. The latest review is selected initially, and changing filters selects a matching review. Findings now show exact source evidence and a distinct suggested-fix panel. The responsive layout constrains tables to their scrolling container and keeps authentication controls accessible on narrow screens.

The API container was rebuilt in place. A separate disposable SQLite-based demo deployment with 12 synthetic reviews was used to verify sign-in, review selection, finding evidence, feedback updating precision, and both visual themes. The actual Reviewbot API remained healthy.


The student then requested a more restrained, developer-oriented visual style. A follow-up revision replaced separate decorative metric cards with a compact summary strip, simplified sign-in, reduced panel radius and visual clutter, and added searchable review history with a bounded scrolling table and sticky column labels. Browser verification filtered the isolated demo to pull request #11 and displayed its SQL injection finding, source evidence, and suggested fix. The live API remained healthy.
