---
title: CatalystIQ API
emoji: 🧠
colorFrom: gray
colorTo: green
sdk: docker
pinned: false
app_port: 7860
---

# CatalystIQ API (FastAPI)

Standalone **Docker** service for the CatalystIQ agent: LangGraph (vision → Tavily → Firecrawl → memory → OpenRouter), Neon/pgvector, and optional **`AGENT_ENABLED`** kill switch.

## Hugging Face Space (direct push)

Use this folder as the **root** of a dedicated Git repo (do not keep `frontend/` in the same repo unless you configure a custom Docker build path in the Space).

### 1. Create the Space

1. Open [New Space](https://huggingface.co/new-space), pick **Docker**, create `yourname/contextengine-api` (name is up to you).
2. Note the Git clone URL, e.g. `https://huggingface.co/spaces/yourname/contextengine-api`.

### 2. Push only `backend/` as repo root

From your machine (replace paths and remote):

```bash
cd path/to/ContextEngine/backend
git init
git add .
git commit -m "ContextEngine API for Hugging Face Space"
git branch -M main
git remote add origin https://huggingface.co/spaces/yourname/contextengine-api
git push -u origin main
```

Use a [HF access token](https://huggingface.co/settings/tokens) as the Git password when prompted.

**Alternative (stay inside the monorepo):** use a subtree split so only `backend/` history goes to HF:

```bash
cd path/to/ContextEngine
git subtree split --prefix=backend -b hf-backend-export
git push https://huggingface.co/spaces/yourname/contextengine-api.git hf-backend-export:main
```

### 3. Space secrets (Settings → Secrets)

Mirror `/.env.example` (no quotes in the HF UI unless your value contains spaces):

| Variable | Purpose |
|----------|---------|
| `OPENROUTER_API_KEY` | OpenRouter chat ([models](https://openrouter.ai/models)) |
| `GOOGLE_API_KEY` | Gemini vision + embeddings |
| `TAVILY_API_KEY` | News discovery |
| `FIRECRAWL_API_KEY` | Article scrape → markdown |
| `FINNHUB_API_KEY` | Optional: Finnhub **company profile** (`profile2`). Daily OHLC uses **Yahoo Finance chart** (no key). |
| `DATABASE_URL` | Neon **pooler** Postgres URL (`sslmode=require`) |
| `CORS_ORIGINS` | Your Vercel origin(s), comma-separated, e.g. `https://my-app.vercel.app` |
| `AGENT_ENABLED` | `true` to run `/agent/run`; `false` to keep the Space up without calling external APIs |

Optional: `TAVILY_MAX_URLS`, `OPENROUTER_MODEL`, `OPENROUTER_API_BASE`, `GEMINI_MODEL`, **`GEMINI_EMBEDDING_MODEL`** (default **`gemini-embedding-001`** for `embedContent`; older **`text-embedding-004`** often returns HTTP 404 on the v1beta API), etc. (see `app/config.py`).

### Neon schema (`market_memory`)

Without **pgvector** + a compatible `market_memory` table, **`memory_persist`** returns `failed`.

The API expects this shape (aliases in code: `asset_ticker` = symbol, `news_snippet` = full briefing text):

```sql
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS market_memory (
    id SERIAL PRIMARY KEY,
    asset_ticker TEXT NOT NULL,
    news_snippet TEXT,
    sentiment_score FLOAT,
    embedding vector(1536),
    created_at TIMESTAMPTZ DEFAULT NOW()
);
```

On insert, the API **prefixes** `news_snippet` with a one-line `[ContextEngine ticker=… move_pct=…]` header and sets **`sentiment_score` to NULL** (reserved for your own use). Similarity search skips rows with **`embedding IS NULL`**.

Use the **pooler** connection string (`sslmode=require`). If the pool stays off, check **`GET /health`** for `database_pool`.

**TLS / asyncpg:** By default the app does **not** pass `ssl=True` to asyncpg (Neon’s `sslmode=require` in the URL is enough). If you see SSL handshake errors, set **`DATABASE_SSL=require`**; for local Postgres without TLS, use **`DATABASE_SSL=disable`**.

When a briefing finishes, **`memory_persist_detail`** (API) shows a redacted Postgres/Gemini error if the insert failed.

### 4. Smoke test

After the Space builds, use the **Space URL** shown in the Hugging Face UI (typically `https://<host>.hf.space`):

- `GET .../health`
- `POST .../agent/run` with JSON `{"ticker":"AAPL","price_move_pct":1.6}`

Open `/docs` for the interactive OpenAPI UI.

## Local Docker

```bash
docker build -t contextengine-api .
docker run --rm -p 7860:7860 --env-file .env contextengine-api
```

## Layout

- `main.py` — FastAPI app, CORS, lifespan
- `app/` — config, graph, integrations
- `database.py` — Neon pool, embeddings, `market_memory`
- `Dockerfile` — listens on **7860** (HF default for Docker Spaces)
