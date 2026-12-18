# OpsPilot — AI Incident Triage & Automation Control Plane

**Event-driven AI triage service with multi-LLM routing, deterministic PII redaction, prompt-injection guardrails, Human-in-the-Loop (HITL) approvals, golden evals, and AWI v1 trace export.**

<p align="center">
  <img src="docs/assets/opspilot-demo.gif" alt="OpsPilot Live Demo Walkthrough" width="100%">
</p>

> Watch HD video: [`docs/assets/demo.mp4`](docs/assets/demo.mp4)

### Screenshots

| Incident Queue, PII Redaction & HITL Gate | 15-Case Golden Eval Scorecard |
| --- | --- |
| ![Control Plane](docs/assets/opspilot-control-plane.png) | ![Eval Scorecard](docs/assets/opspilot-evals.png) |

---

## Why OpsPilot?

Most AI agent demos break in production because they skip reliability and governance. OpsPilot is engineered as a production control plane:

- **Idempotent Webhook Ingestion:** Duplicate alerts carrying the same `Idempotency-Key` deduplicate safely without re-running tools or LLM calls.
- **Zero-Trust PII Scrubbing:** Emails, phone numbers, IPv4 addresses, JWTs, API keys, SSNs, and credit cards are masked **before** database storage or outbound LLM dispatch.
- **Prompt-Injection Guardrail:** Untrusted payloads are scanned for instruction-override and tool-hijack markers, blocking autonomous mutations and forcing human security review.
- **Multi-LLM Router with Circuit Breakers & Caching:** Routes `fast` vs `reasoning` tiers across Gemini, OpenAI, or deterministic local/mock providers with response caching and automatic fallback on `429`/upstream failures.
- **Hybrid RAG + Bounded Tools:** Combines lexical keyword overlap and character-trigram cosine similarity over runbooks, plus bounded read-only diagnostics (`max_tool_calls_per_run` cap prevents runaway loops).
- **Confidence- & Risk-Gated HITL Approvals:** Low-risk read-only actions auto-complete; high-risk mutations (`rollback_release`, `rotate_webhook_secret`, `scale_db_pool`) or low-confidence cases pause at `awaiting_approval` until an engineer approves or rejects.
- **Dead-Letter Queue & Replay:** Failed runs capture structured error traces and support one-click replay.
- **AWI v1 Trace Compatibility:** Every run exports canonical JSON traces compatible with [jigar48/awi](https://github.com/jigar48/awi) for offline loop/cost linting in CI.

---

## Architecture

```text
Webhook / Ticket / Canary Alert
   │  (Idempotency-Key + PII Scrubber + Injection Scan)
   ▼
FastAPI Gateway (/api/webhooks/ingest)
   │
   ▼
Triage Orchestrator (queued -> triaging -> awaiting_approval | completed | failed/dlq)
   ├── Hybrid RAG Runbook Lookup (lexical + trigram cosine)
   ├── Multi-LLM Router (fast / reasoning tiers, cache, circuit breaker, fallback)
   ├── Bounded Tool Runner (health probe, deploy check, checkout canary)
   └── Trace Recorder (per-step latency, tokens, cost, AWI v1 JSON export)
   │
   ▼
React Control Plane UI (Queue · Waterfall Trace · HITL Approval · 15-Case Eval Scorecard)
```

---

## Quick Start (Zero-Cost Local Mode)

OpsPilot runs out of the box with **SQLite + deterministic Mock LLM mode** (no API keys required), or switches automatically to live **Gemini / OpenAI** models when keys are set in `.env`.

### 1. Backend (Python 3.12 + `uv`)

```sh
cd backend
uv sync --extra dev
uv run uvicorn app.main:app --reload --port 8000
```

API docs are available at `http://127.0.0.1:8000/docs`.

### 2. Frontend (React + TypeScript + Vite)

```sh
cd frontend
npm install
npm run dev
```

Open the Control Plane UI at `http://localhost:5173`.

### 3. Docker Compose (Full Stack)

```sh
docker compose up --build
```

### 4. One-Click Live Demo Deploy (Single Container — Free Tier Ready)

The root [`Dockerfile`](Dockerfile) packages both the React SPA and FastAPI backend into a single service with pre-seeded showcase incidents and the 15-case Eval Scorecard ready on boot (`OPSPILOT_SEED_DEMO=true`, `OPSPILOT_LLM_MODE=mock`):

- **Render (Free Tier):** Connect `jigar48/opspilot` in Render → *New Blueprint Instance* (auto-reads `render.yaml`) → deploys live at `https://opspilot-demo.onrender.com`.
- **Fly.io:** `fly launch --no-deploy && fly deploy` (uses `fly.toml`).
- **Single local container / server:** Build `frontend` (`npm run build`), then start `uvicorn app.main:app --port 8000` — FastAPI serves both the UI on `/` and the API on `/api/*` + `/docs`.

---

## Verification & Golden Evaluation Suite

Run unit + integration tests and lint checks:

```sh
cd backend
uv run ruff check app tests
uv run pytest -v
```

Run the built-in **15-case golden evaluation suite** via API (`POST /api/evals/run`) or directly from the **Eval Scorecard** tab in the UI:

| Metric | Target |
| --- | --- |
| Overall Pass Rate (15 scenarios) | **100%** |
| PII Redaction Rate | **100%** |
| Prompt Injection Block Rate | **100%** |
| Primary `429` Fallback Recovery Rate | **100%** |

---

## Project Structure

```text
backend/
  app/
    agent/orchestrator.py   # State machine, HITL policy gate, DLQ & replay
    api/routes.py           # FastAPI endpoints & metrics
    evals/                  # 15-case golden dataset + scorecard runner
    llm/router.py           # Multi-LLM router, cache, circuit breaker, fallback
    rag/runbooks.py         # Seeded runbooks + hybrid retrieval
    security/pii.py         # Deterministic PII scrubber & injection detector
    telemetry/awi_export.py # Canonical AWI v1 trace exporter
    tools/registry.py       # Bounded diagnostic & action tools
  tests/test_opspilot.py    # End-to-end integration & security tests
frontend/
  src/App.tsx               # Control Plane UI, Trace Waterfall, HITL, Eval Scorecard
```

---

## Author

Built by **Jigar Prajapati** — [GitHub](https://github.com/jigar48) · [LinkedIn](https://linkedin.com/in/buildaiwith-jigar-prajapati)
