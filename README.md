# Enterprise Knowledge Agent

An enterprise knowledge agent that lets employees ask questions across company
documents and receive grounded, auditable answers.

Instead of simply generating a response, every answer should include:

- **Answer**
- **Source document**
- **Section**
- **Evidence**

That makes the project a strong Retrieval-Augmented Generation (RAG)
demonstration: users can verify where each answer came from.

## What the agent can learn from

Give the agent a company's:

1. HR policies
2. SOPs
3. IT policies
4. Procurement policies
5. Finance manuals
6. Product manuals
7. Training material
8. FAQs
9. Contracts
10. Sales data
11. Revenue data

## Example employee questions

- What is the travel reimbursement policy?
- What is the approval limit for purchase orders above ₹10 lakh?
- What documents are required to onboard a supplier?
- What is the leave policy?
- Who approves this expenditure?

## Architecture

```text
Company documents and structured data
        ↓
Parsing, normalization, and source metadata
        ↓
LangChain Documents
        ↓
Ollama embeddings and Neo4j vector indexes
        ↓
Retriever finds relevant evidence
        ↓
LangGraph workflow coordinates retrieval, validation, and answer generation
        ↓
Answer + source document + section + evidence
```

LangChain provides the document, embedding, retriever, and model interfaces.
Ollama generates embeddings through its OpenAI-compatible endpoint. Neo4j stores
vectors persistently and retrieves semantically relevant graph nodes.
LangGraph will coordinate the multi-step RAG process, including retrieving
evidence, checking that it is sufficient, generating a grounded answer, and
returning citations.

## Current prototype

The current implementation is the employee-data vertical slice:

- Imports employee data from Excel.
- Normalizes employee records and preserves source-row metadata.
- Writes employees and departments to Neo4j.
- Converts each employee into a LangChain `Document`.
- Creates and updates a persistent Neo4j employee vector index.
- Performs semantic search over the indexed employee documents.

Employee and policy embeddings are stored on Neo4j nodes. The application does
not rely on local FAISS files for retrieval.

## Run the current prototype

Set the required Neo4j values in `.env`:

```text
NEO4J_URI=...
NEO4J_USERNAME=...
NEO4J_PASSWORD=...
OLLAMA_EMBED_BASE_URL=http://your-ollama-host:11434/v1
OLLAMA_API_KEY=ollama
EMBEDDING_MODEL=nomic-embed-text
EMBEDDING_DIMENSIONS=768
RETRIEVAL_TOP_K=5
RAG_MIN_SIMILARITY_SCORE=0.4
RAG_MIN_EMPLOYEE_SIMILARITY_SCORE=0.4
```

Ingest the employee spreadsheet into Neo4j and its vector index:

```bash
uv run python -m app.main --email admin@example.com ingest
```

Search the Neo4j employee vector index:

```bash
uv run python -m app.main --email admin@example.com search "people in Finance"
```

Limit the number of returned results when needed:

```bash
uv run python -m app.main --email admin@example.com search "Python and Neo4j experience" --limit 3
```

The application sends text to the configured Ollama embedding endpoint. Ensure
the configured embedding model is available to that endpoint.

## Current expansion areas

The application now includes multi-format document intelligence, grounded
LangGraph workflows, cited answers, persistent chat sessions, policy-version
comparison, compliance review, performance observability, and allowlisted
agent actions. Remaining production work is primarily identity/RBAC, external
enterprise connectors, and deployment-specific scaling.

## Policy PDF ingestion and evidence search

Place a policy PDF anywhere in the project, for example
`data/raw/policies/travel_reimbursement_policy.pdf`, then ingest it:

```bash
uv run python -m app.main --email admin@example.com ingest-policy \
  data/raw/policies/travel_reimbursement_policy.pdf
```

The importer uses LangChain's PDF loader and text splitter. Every chunk retains
the source document, page number, section heading (when detected), and chunk
number. Chunks are stored as `PolicyChunk` nodes in a dedicated Neo4j vector
index.

Each upload creates a versioned graph model:

```text
(:PolicyDocument {source_hash, version, policy_type, owner_department,
                  effective_date, status})
  -[:HAS_SECTION]->(:PolicySection)-[:HAS_CHUNK]->(:PolicyChunk {embedding})
```

Uploading a changed copy of the same filename creates a new document version
and marks the former active version as `superseded`. The API searches only
active versions by default.

Search the policy evidence:

```bash
uv run python -m app.main --email admin@example.com search-policy "What is the travel reimbursement policy?"
```

The command returns retrieved evidence with the source document, section, and
page. The next LangGraph stage will use these evidence chunks to create the
final grounded answer.

## Grounded policy answers with LangGraph

The `ask-policy` command runs a LangGraph workflow with four stages:

1. Retrieve the most relevant Neo4j vector-index evidence chunks.
2. Validate that source-backed evidence exists and is relevant enough.
3. Generate an answer using only those chunks through the configured
   OpenAI-compatible model endpoint.
4. Return the answer and the source document, section, and page for its
   citations.

Ensure the answer endpoint and model in `CHAT_BASE_URL` and
`CHAT_MODEL`/`HF_MODEL_ID` are available. Then run:

```bash
uv run python -m app.main --email admin@example.com ask-policy \
  "What are the roles and responsibilities in the CyberSafety policy?"
```

If Neo4j cannot retrieve sufficiently relevant evidence, the workflow stops
before calling the model and reports that it cannot provide a source-backed
answer. Adjust `RAG_MIN_SIMILARITY_SCORE` only after evaluating your own policy
question set; higher values are stricter.

### Hugging Face chat models

The answer model is configured independently from the Ollama embedding model.
For a Hugging Face model served by vLLM, set:

```dotenv
CHAT_MODEL_PROVIDER=vllm
CHAT_BASE_URL=http://your-vllm-host:8000/v1
HF_MODEL_ID=AritraNa/Llama-3.2-3B-Instruct-kn-ag-merged
CHAT_API_KEY=your-vllm-api-key
```

`HF_MODEL_ID` is sent as the model name unless `CHAT_MODEL` is set. Use
`CHAT_MODEL` when vLLM was started with a custom `--served-model-name`. The
vLLM service—not this API process—uses `HF_TOKEN` to download private or gated
Hub repositories.

Models available through Hugging Face Inference Providers can be called without
a separate vLLM server:

```dotenv
CHAT_MODEL_PROVIDER=huggingface
HF_MODEL_ID=owner/provider-supported-model
HF_TOKEN=hf_your_inference_token
# Optional override:
# HF_INFERENCE_BASE_URL=https://router.huggingface.co/v1
```

The Hugging Face router only serves models backed by an inference provider.
For other Hub repositories, including independently uploaded merged models,
serve the repository with vLLM and use the first configuration.

### OpenRouter model fallbacks

For OpenRouter, `CHAT_MODEL` can be an ordered JSON array:

```dotenv
CHAT_BASE_URL=https://openrouter.ai/api/v1
CHAT_API_KEY=your-openrouter-api-key
CHAT_MODEL='["provider/first:free","provider/second:free"]'
```

The first entry is the primary model. OpenRouter tries later entries when an
earlier model cannot serve the request. A single model name still works as
before. Model fallback handles provider errors and availability; it does not
replace an answer that completed with poor content. Choose fallback models
that support the features your workflows use, such as streaming and tool calls.

## Next.js application

### Docker

Docker runs the Next.js web/API gateway and the private Python processing API.
Only Next.js is published on port 8000; the Python API is reachable only over
the Compose network. Uploaded files and SQLite state remain in persistent named
volumes. Neo4j and model endpoints are configured in `.env` and are not created
by Compose. Copy the example environment file and replace its connection values:

```bash
cp .env.example .env
```

Start the application:

```bash
docker compose up -d --build
```

The Next.js UI and public API are available at `http://localhost:8000` and
`http://localhost:8000/v1/`. Existing UI URLs such as `/ui/policies-ask.html`
and API documentation at `/docs` are preserved. For services running on the
Docker host (including Ollama), use `host.docker.internal` rather than
`localhost` in `.env`. View logs with `docker compose logs -f web api`; stop the
services while retaining uploads with `docker compose down`.

For local development, use the API exposed by Compose at
`http://127.0.0.1:8001`, or run the Python API separately on port 8001:

```bash
uv run uvicorn app.api.server:app --reload --port 8001
```

In another terminal, point Next.js at it and start the web/API gateway:

```bash
BACKEND_PORT=http://127.0.0.1:8001 FRONTEND_PORT=http://localhost:3000 AUTH_COOKIE_SECURE=false npm run dev
```

Open `http://localhost:3000/ui/`. Set `AUTH_COOKIE_SECURE=false` only for local
HTTP development. The Next.js `/v1/*` route handlers forward requests and
responses to the private Python service using the server-side `BACKEND_PORT`.
Browser requests stay same-origin at the Next.js `/v1/*` endpoints, while
`FRONTEND_PORT` configures the expected browser origin for mutation checks.
The routes preserve cookies and CSRF headers,
stream multipart uploads and downloads, and pass NDJSON chunks through without
buffering. Keep both values server-side; they are never sent to browsers.
`/health` checks the Python service and `/ready` also verifies Neo4j.

All `/v1/*` routes except login require a signed-in account. Feature-specific
admin and HR keys are no longer accepted. `/health` remains a dependency-free
liveness check; `/ready` verifies Neo4j.

### Organization login and access

Create the first organization and administrator once (password is prompted):

```bash
uv run python -m app.security.bootstrap --organization "My organization" --email admin@example.com
```

Use `/ui/login.html`, then **Settings** at the bottom of the sidebar to create
departments, roles, and accounts. Roles grant department access and capabilities;
users automatically retain access to their own department. Only organization
administrators manage identity settings. Administrators can read shared documents
in their organization but cannot read other users' personal documents.

Ingestion asks for **Personal**, **Department**, or **Organization** visibility.
Personal is the default. Shared publishing requires `upload_shared`; department
publishing also requires access to the selected department. Document access can
be changed in Settings. Employee imports require `manage_employees` and sheet
department names must already exist in Settings. Employee search and analytics
respect both the source file's visibility and the employee's department.
Compensation and original employee spreadsheet downloads require
`view_compensation`; a whole employee spreadsheet download also requires access
to every department represented in that file. For repeated employee imports, the
newest authorized record per employee is used for search and headcounts. Shared
document deletion requires `delete_shared`.

`POST /v1/auth/login` accepts `email` and `password` and sets an eight-hour
HttpOnly, SameSite=Strict session cookie. `GET /v1/auth/me` supplies the current
identity and CSRF token. Send that token as `X-CSRF-Token` for mutations, including
`POST /v1/auth/logout`. The browser handles this automatically. Use HTTPS in
shared deployments; set `AUTH_COOKIE_SECURE=false` only for local HTTP development.
`LOCAL_DEMO_MODE` bypasses the cross-origin/Fetch Metadata mutation check for
local demos; authentication and CSRF token checks still apply.

Neo4j stores organizations, users, role grants, department relationships, sessions,
and document access metadata. SQLite continues to store chats, drafts, feedback,
action records, and metrics. Chats, generated drafts, feedback and action results
are private to the creating user. Feedback approval additionally requires
`review_feedback`, and action approval requires `approve_actions`. Private drafts
and their feedback are not shared with another reviewer automatically.

Permission changes take effect on the next request. As a conservative revocation
policy, changing organization settings or document access invalidates retained
chat history, generated drafts, feedback guidance, and action records for that
organization; create a fresh result after the change. Source documents remain
available under their current permissions. Metrics are organization-scoped.
Retrieval applies access predicates before ranking and model context assembly;
exact cosine scoring over authorized records avoids global top-k starvation.
This favors access correctness over ANN performance for large collections.

Existing unclassified data is hidden, including legacy SQLite conversations and
drafts whose ownership cannot be inferred. Inventory legacy uploads first:

```bash
uv run python -m app.security.migrate --email admin@example.com
```

Then classify one explicitly identified upload and reindex it without deleting its
file. Supply its actual owner, visibility, and department when applicable:

```bash
uv run python -m app.security.migrate --email admin@example.com \
  --path data/uploads/policies/example--UPLOAD_ID.pdf \
  --owner-email owner@example.com --visibility department --department-id DEPARTMENT_ID
```

Old graph records remain quarantined. Legacy chats/drafts are not automatically
assigned to an administrator. Back up Neo4j and `data/state/agent.db` before migration.

### Policy endpoints

- `POST /v1/policies/upload` accepts one PDF under `file`. Optional multipart
  fields are `policy_type`, `owner_department`, `effective_date`, and `version`.
- `POST /v1/policies/search` and `POST /v1/policies/ask` accept `query`,
  `limit`, and optional `policy_type`, `owner_department`, `effective_date`,
  and `status` metadata filters. `status` defaults to `active`.
- `POST /v1/compliance/review` accepts a supported document under `file`, optional
  multipart `instructions`, and an optional `session_id`. With a session ID, the
  uploaded file is retained for follow-up requests that send the same ID and omit
  `file`. The response returns the session ID and document name. The Compliance
  Agent restores the attachment and answer history after reload; New chat clears
  both. Inactive sessions and their retained files expire after
  `CHAT_SESSION_TTL_SECONDS` (default: 3600 seconds).

### Document intelligence and comparison

`POST /v1/policies/upload` accepts PDF, DOCX, TXT, Markdown, HTML, EML, CSV,
XLSX, and SQLite files. Image-only PDF pages use Tesseract OCR when normal PDF
extraction returns no text. Tabular and database ingestion limits are controlled
by `DOCUMENT_MAX_TABULAR_ROWS` and `DOCUMENT_MAX_DATABASE_ROWS`.

- `POST /v1/knowledge/websites` downloads and indexes one public HTTP(S) page.
  Private, loopback, and link-local destinations are rejected.
- `POST /v1/policies/compare` creates an added/removed/modified/unchanged
  clause-level comparison between two upload IDs.
- `/ui/policies-compare.html` provides the version-comparison interface.

### Persistent memory, observability, and agent actions

Chat turns, request metrics, and agent-action audits are stored in the SQLite
database configured by `APP_STATE_DB_PATH`. Docker Compose persists this file in
the `state` volume.

- `GET /v1/observability/summary` and `/v1/observability/events` expose latency
  and error telemetry without storing prompts or answers.
- `/ui/observability.html` displays the persisted metrics.
- `POST /v1/agent/actions` executes allowlisted read-only tools immediately.
  `delete_policy_upload` is recorded as `pending_approval` and executes only
  through `POST /v1/agent/actions/{action_id}/approve` by an account with
  `approve_actions` and the required document permissions.
- `POST /v1/agent/run` lets the configured chat model select up to three
  allowlisted tools for a natural-language task, then summarizes completed
  read-only results or returns the pending approval record.
- `GET /v1/agent/actions` provides the persistent action audit trail.

### Document drafting and reviewer feedback

Three independent workflows are available in the browser under **Drafting**:

- **Documents:** Upload any DOCX as a starting template using
  `POST /v1/templates/upload`. Named placeholders such as `{{client_name}}`
  and `{{matter}}` are optional. The Drafting page accepts a prompt to create
  a new document or edit existing template text, and optional field overrides.
  List templates with `GET /v1/templates`, then call `POST /v1/documents/generate`
  with `template_id` and a `fields` object. The response includes a draft ID,
  preview, and authenticated download URL. `POST /v1/documents/generate/stream`
  also emits NDJSON `status`, `token`, and `done` events for progressive preview.
- **Feedback:** `POST /v1/feedback` records a correction and reason against a
  draft. `GET /v1/feedback?status_filter=pending` lists the review queue.
  `POST /v1/feedback/{feedback_id}/approve` indexes approved feedback in
  Neo4j. Pending feedback does not influence generation.
- **Policy responses:** `POST /v1/responses/draft` drafts from active policy
  evidence and returns citations. `POST /v1/responses/draft/stream` emits
  NDJSON `token` events as model text arrives and a final `done` event with
  the saved draft and citations. Approved feedback may guide wording, while
  active policies remain the source for factual claims.

Templates and generated DOCX files are stored under `data/uploads/`; draft and
review records use `APP_STATE_DB_PATH`. All outputs require human review.
Shared template upload requires `upload_shared`; feedback approval requires
`review_feedback` and access to the associated draft.

### Employee endpoints

- `POST /v1/employees/upload` accepts one `.xlsx` file as multipart form data
  under the `file` field, imports it into Neo4j, and refreshes employee vectors.
- `POST /v1/employees/search` and `POST /v1/employees/ask` accept optional
  `department`, `location`, `job_title`, `skills`, and `min_experience_years`
  filters in addition to `query` and `limit`.
- Salary is excluded from ordinary retrieval and answers unless the signed-in
  account has the `view_compensation` capability.

To upgrade employees already indexed before these fields were added:

```bash
uv run python -m app.security.migrate --email admin@example.com
```

For example, upload a policy:

```bash
curl -X POST http://127.0.0.1:8000/v1/policies/upload \
  -F "file=@data/raw/policies/CyberSafety_digital_citizenship_and_responsible_AI_technology_use_policy.pdf"
```

Search its evidence:

```bash
curl -X POST http://127.0.0.1:8000/v1/policies/search \
  -H "Content-Type: application/json" \
  -d '{"query":"Roles and Responsibilities in the CyberSafety policy","limit":3,"policy_type":"IT"}'
```

Ask for a grounded policy answer:

```bash
curl -X POST http://127.0.0.1:8000/v1/policies/ask \
  -H "Content-Type: application/json" \
  -d '{"query":"Who is responsible for cyber safety?","limit":3}'
```

## Retrieval evaluation

`data/evals/policy_retrieval.json` is a small retrieval-regression dataset.
Add representative questions whenever a real policy issue is found, then run:

```bash
uv run python -m app.evaluation.policy_retrieval --email admin@example.com
```

The evaluator checks that the expected policy-type filter retrieves evidence
containing the expected concepts. It exits non-zero on a regression, so it can
also be used in CI after policy fixtures have been ingested.

## Fine-tuning dataset

Fine-tuning data is separate from retrieval evaluation data. Company documents
and current employee records remain in Neo4j; the chat-model dataset teaches
grounded answering, citation use, refusal behavior, calculations, and resistance
to instructions embedded in retrieved text.

The canonical dataset is `data/fine_tuning/grounded_rag.jsonl`. It contains
3,000 unique synthetic conversations: 1,650 policy examples and 1,350 employee
examples across 300 source-isolated groups. Each line contains top-level `system`,
`user`, and `assistant` strings plus review metadata; no message array is used:

- `domain`: `policy` or `employee`.
- `task_type`: the behavior represented by the example.
- `source_document_ids`: stable IDs for every source used by the example.
- `split_group`: examples that must remain in the same dataset split.
- `data_classification`: `synthetic`, `deidentified`, or `internal_approved`.
- `expected_behavior`: `answer` or `refusal`.

Regenerate the canonical dataset deterministically after changing its templates:

```bash
python3 tools/generate_fine_tuning_dataset.py
```

An independent 300-row evaluation dataset is available at
`data/fine_tuning/eval.jsonl`. It contains 150 policy and 150 employee examples
using source IDs, topics, departments, employee cohorts, and prompts that do not
appear in the training corpus. Upload this file as the trainer's evaluation
dataset; do not add it to the training dataset.

Regenerate it with:

```bash
python3 -m tools.generate_eval_dataset
```

Validate examples without producing files:

```bash
uv run python -m app.evaluation.fine_tuning_dataset --validate-only
```

Compile deterministic train, validation, and test JSONL files:

```bash
uv run python -m app.evaluation.fine_tuning_dataset
```

Generated files are written under `data/fine_tuning/compiled/` and are ignored
by Git. The compiler rejects duplicate IDs, missing conversation fields, unsupported or
missing citations, and any source document assigned to multiple split groups.
Splits are made by source group rather than individual example so paraphrases or
examples from the same source cannot leak into evaluation.

Before adding real examples, remove production PII and secrets or obtain explicit
approval for internal training use. Keep a locked test split, review every gold
answer against its cited evidence, and compare the fine-tuned model with its base
model on citation accuracy, unsupported claims, refusal accuracy, and employee
calculation accuracy.

The generated corpus is a synthetic bootstrap dataset. Before production model
training, have policy and HR domain owners review representative samples and add
real, approved failure cases from the application. Synthetic volume should not
replace expert-reviewed examples.

Upload and ingest employee data:

```bash
curl -X POST http://127.0.0.1:8000/v1/employees/upload \
  -F "file=@data/raw/employees.xlsx"
```

Search or ask about employees:

```bash
curl -X POST http://127.0.0.1:8000/v1/employees/search \
  -H "Content-Type: application/json" \
  -d '{"query":"people in Finance","limit":3}'

curl -X POST http://127.0.0.1:8000/v1/employees/ask \
  -H "Content-Type: application/json" \
  -d '{"query":"Who works in Finance?","limit":3}'
```

Uploads are limited to 50 MiB by default. Set `MAX_UPLOAD_BYTES` in `.env` to
change that limit.
