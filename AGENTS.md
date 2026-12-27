# Repository Guidelines

## Project Structure & Module Organization

This repository contains a Next.js web/API gateway and a Python FastAPI
processing service in the same `app/` tree. Next.js routes and UI live in
`app/page.tsx`, `app/layout.tsx`, `app/ui/`, and `app/v1/`; the shared shell is
in `app/app-sidebar.tsx`. The user-facing legacy page markup is in
`app/ui-pages/`, rendered by `app/ui-page.tsx`, with browser behavior in
`public/app-assets/*.js` and styles in `public/app-assets/*.css`. Keep new UI
components in the relevant TSX route and keep page-specific legacy markup
isolated to `app/ui-pages/` when a migration is not practical.

The Python service keeps HTTP routes and request models in `app/api/`,
ingestion in `app/ingestion/`, Neo4j schema and repositories in `app/graph/`,
vector retrieval in `app/retrieval/`, and LangGraph workflows in
`app/workflows/`. Retrieval regression data belongs in `data/evals/`;
runtime uploads under `data/uploads/` are generated data and should not be
committed. The `tests/` directory is reserved for automated tests.

## Build, Test, and Development Commands

- `npm run dev` starts the Next.js gateway, normally at `http://localhost:3000`.
- `uv run uvicorn app.api.server:app --reload --port 8001` starts the Python
  processing API for local development.
- `BACKEND_PORT=http://127.0.0.1:8001 FRONTEND_PORT=http://localhost:3000 AUTH_COOKIE_SECURE=false npm run dev`
  runs the gateway against the local Python API.
- `docker compose up -d --build` runs the web and API services with persisted
  uploads; the published web entry point is `http://localhost:8000`.
- `npm run typecheck` validates the TypeScript application.
- `npm run build` validates the production Next.js build.
- `uv run python -m app.evaluation.policy_retrieval` runs the policy retrieval
  regression dataset; ingest the matching policy fixtures first.
- `uv run python -m app.main search-policy "leave policy"` is a quick
  end-to-end Neo4j retrieval smoke test.

## Coding Style & Naming Conventions

Use Python 3.12, four-space indentation, type hints on public functions, and
`snake_case` for modules, functions, variables, and API helpers. Use
`PascalCase` for classes, Pydantic models, and React components. Keep route
handlers thin; put Neo4j queries in repositories or vector-store classes and
RAG decisions in workflows. Use `pathlib.Path` for file paths and preserve
source metadata on every ingested document. Use TypeScript for Next.js code,
keep client components focused, and prefer accessible semantic HTML and
labels. Shared browser behavior belongs in `public/app-assets/app.js` or
`drafting.js`; shared styling belongs in `styles.css` and `drafting.css`.
Responsive layouts must work from 320px through desktop widths: avoid fixed
viewport-dependent widths, preserve 44px touch targets, and test navigation,
forms, tables, and fixed chat composers at narrow widths.

## Testing Guidelines

Add focused tests in `tests/` using names such as `test_policy_upload.py` and
`test_delete_policy_removes_graph.py`. Mock Neo4j and model/embedding clients
for unit tests; reserve live Neo4j checks for explicit integration runs. When
changing retrieval, update the relevant JSON fixture in `data/evals/` and run
its evaluator. At minimum, run `python3 -m py_compile` on changed Python files,
`npm run typecheck` for TSX changes, and `node --check` on changed files under
`public/app-assets/`.

## Commit & Pull Request Guidelines

Use concise, imperative Conventional Commit-style subjects, e.g.
`feat: add policy deletion endpoint` or `refactor: simplify upload metadata`.
Keep commits scoped. PRs should explain behavior and data-model changes, list
validation performed, link related issues, and include UI screenshots for
visual changes. Never commit `.env` values, credentials, or uploaded documents.

## Configuration & Data Safety

Configure Neo4j, Ollama, and optional `HR_API_KEY` in `.env`. Treat graph
mutation and upload deletion as destructive: identify the source path or ID
first, and ensure graph records and stored files are handled together.

<!-- BEGIN:nextjs-agent-rules -->

## This is NOT the Next.js you know

This version has breaking changes — APIs, conventions, and file structure may all differ from your training data. Read the relevant guide in `node_modules/next/dist/docs/` (resolved from this file's directory; in monorepos the `next` package may not be visible from the repo root) before writing any code. Heed deprecation notices.

This block is written and re-added by `next dev` — verify at `node_modules/next/dist/server/lib/generate-agent-files.js`. Removing it from a diff only re-creates the uncommitted change; committing it with your work keeps the tree clean.

<!-- END:nextjs-agent-rules -->

<!-- BEGIN:nextjs-agent-upgrade -->

## Next.js upgrade reminders

Upgrade reminders emitted by this project's installed Next.js CLI during `next dev` or `next build` are part of the `experimental.agentUpgrade` workflow. Follow these reminders' instructions while respecting user instructions declining upgrades.

<!-- END:nextjs-agent-upgrade -->
