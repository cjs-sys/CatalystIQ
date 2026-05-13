# CatalystIQ

**CatalystIQ** is a full-stack app that turns price action and research into **chart-aware equity briefings**: daily OHLC, optional chart vision (Gemini), news discovery (Tavily), article extraction (Firecrawl), LangGraph orchestration, and OpenRouter for synthesis plus per-session chart hover notes. Optional **Neon Postgres + pgvector** stores briefings for semantic recall.

This repository is a **monorepo**:

| Path | Stack | Role |
|------|--------|------|
| [`backend/`](backend/) | Python 3.12, FastAPI, LangGraph, asyncpg | REST API, agent pipeline, market data |
| [`frontend/`](frontend/) | Next.js 15, React 19, Tailwind | Web UI: ticker, chart, briefing, watchlist (browser) |

Product context and roadmap-style notes: [`CatalystIQ_PRD.md`](CatalystIQ_PRD.md).

**Not investment advice.** Outputs can be wrong or stale; verify against primary sources.

---

## Architecture (high level)

```mermaid
flowchart LR
  subgraph ui [Frontend]
    Next[Next.js]
  end
  subgraph api [Backend FastAPI]
    M["GET /market"]
    A["POST /agent/run"]
    H["GET /health"]
  end
  subgraph agent [LangGraph]
    YF[Yahoo OHLC]
    Tav[Tavily]
    FC[Firecrawl]
    Mem[(Neon pgvector)]
    OR[OpenRouter]
  end
  Next --> M
  Next --> A
  A --> agent
  agent --> Mem
```

1. **Market** — Yahoo Finance daily bars (no key) + optional Finnhub company profile.
2. **Agent** — Vision (optional chart image) → Tavily → scrape URLs → retrieve similar past briefings → OpenRouter briefing → second pass for **hover JSON** (+ optional per-date Tavily for hover).
3. **Memory** — Embeddings (Gemini) + `market_memory` table when `DATABASE_URL` is set.

---

## Prerequisites

- **Python 3.12+** (matches [`backend/Dockerfile`](backend/Dockerfile))
- **Node.js 20+** ([`frontend/package.json`](frontend/package.json) `engines`)
- API keys as listed below (only some are required for a minimal run)

---

## Quick start (local)

### 1. Backend

```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env — at minimum set OPENROUTER_API_KEY and AGENT_ENABLED=true for /agent/run
uvicorn main:app --reload --host 127.0.0.1 --port 7860
```

- Interactive docs: `http://127.0.0.1:7860/docs`
- Health: `GET http://127.0.0.1:7860/health`

### 2. Frontend

```bash
cd frontend
npm install
cp .env.example .env.local
# Set NEXT_PUBLIC_API_URL=http://127.0.0.1:7860 (no trailing slash)
npm run dev
```

Open `http://localhost:3000`.

---

## HTTP API (backend)

| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/health` | Liveness, configured keys, DB pool, agent graph ready |
| `GET` | `/market/{ticker}?range=2y` | Daily OHLC + optional profile; `range` ∈ `6mo` \| `1y` \| `2y` \| `5y` |
| `POST` | `/agent/run` | Run full agent; returns briefing, hover points, significant sessions, optional series echo, memory persist codes |

CORS allows `http://localhost:3000` and `http://127.0.0.1:3000` by default; add production origins via **`CORS_ORIGINS`** (comma-separated) in backend `.env`.

---

## Environment variables

### Backend

Copy [`backend/.env.example`](backend/.env.example) → `backend/.env`. Highlights:

| Variable | Required for | Notes |
|----------|----------------|--------|
| `OPENROUTER_API_KEY` | Briefings + hover LLM | Core text model via OpenRouter |
| `GOOGLE_API_KEY` | Chart vision + embeddings | Gemini; needed to **save** briefings to DB |
| `TAVILY_API_KEY` | News discovery | Steers research queries |
| `FIRECRAWL_API_KEY` | Full article text | Falls back to Tavily snippets only if unset |
| `DATABASE_URL` | `market_memory` persistence + similarity | Neon pooler URL, `sslmode=require` typical |
| `FINNHUB_API_KEY` | Company card only | OHLC does **not** use Finnhub |
| `AGENT_ENABLED` | `/agent/run` | `false` → 503 on agent route; API can still serve `/market` |
| `CORS_ORIGINS` | Browser from deployed UI | e.g. `https://your-app.vercel.app` |

Optional tuning (delays, token ceilings, skip hover LLM, per-date Tavily for hovers) is documented inline in `.env.example`.

Default **`OPENROUTER_APP_NAME`** remains **`ContextEngine`** for upstream compatibility unless you override it.

### Frontend

Copy [`frontend/.env.example`](frontend/.env.example) → `frontend/.env.local`:

- **`NEXT_PUBLIC_API_URL`** — Backend origin, **no trailing slash** (e.g. `https://your-api.hf.space` or `http://127.0.0.1:7860`).

---

## Database (Neon + pgvector)

Schema and insert behavior for **`market_memory`** are described in [`backend/README.md`](backend/README.md) (Neon section). Briefing text is stored with a **`[ContextEngine ticker=… move_pct=…]`** line prefix for compatibility with existing tooling.

---

## Deployment

- **Backend (Docker, Hugging Face Spaces, etc.)** — See [`backend/README.md`](backend/README.md): secrets, CORS, port **7860**, smoke tests.
- **Frontend (Vercel)** — See [`frontend/README.md`](frontend/README.md): set `NEXT_PUBLIC_API_URL`, align `CORS_ORIGINS` on the API with your Vercel URL.

---

## Git and this repo

- **Do not commit** `frontend/node_modules/`, `frontend/.next/`, `backend/.venv/`, or any **`.env`** files with secrets. Root [`.gitignore`](.gitignore) should list `node_modules/`, `frontend/node_modules/`, `.env`, etc.
- GitHub rejects files **> 100 MB**; native Next.js SWC binaries under `node_modules` can exceed that. If a push fails for that reason, remove `node_modules` from Git history (see GitHub’s docs on large files) or start a fresh repo with a clean `.gitignore` before the first `git add`.

---

## Scripts reference

| Location | Command | Purpose |
|----------|---------|---------|
| `frontend/` | `npm run dev` | Next dev server (Turbopack) |
| `frontend/` | `npm run build` / `npm start` | Production build / serve |
| `backend/` | `uvicorn main:app --host 0.0.0.0 --port 7860` | Production-style API |

---

## License / contributing

Add a `LICENSE` and contribution guidelines when you are ready; this README is documentation-only unless you specify otherwise.

---

## Further reading

- [`backend/README.md`](backend/README.md) — HF Space deploy, Neon `market_memory` SQL, Docker tags
- [`frontend/README.md`](frontend/README.md) — Vercel env and CLI deploy
- [`CatalystIQ_PRD.md`](CatalystIQ_PRD.md) — Product narrative and stack table
