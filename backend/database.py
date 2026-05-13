"""Neon (pooler) persistence: Gemini embeddings and pgvector similarity on market_memory."""

from __future__ import annotations

import logging
import re

import asyncpg
import httpx

from app.config import Settings
from app.integrations import gemini_embed_text

_LOG = logging.getLogger(__name__)


def _vector_literal(values: list[float]) -> str:
    return "[" + ",".join(f"{float(v):.8f}" for v in values) + "]"


def normalize_embedding(values: list[float], dim: int) -> list[float]:
    if len(values) == dim:
        return values
    if len(values) > dim:
        return values[:dim]
    return values + [0.0] * (dim - len(values))


def _database_ssl_kwarg(ssl_mode: str) -> dict:
    """asyncpg TLS. For Neon, prefer DATABASE_URL sslmode=require without also forcing ssl=True."""
    raw = ssl_mode.strip().lower()
    if raw in {"", "auto"}:
        return {}
    if raw in {"disable", "off", "false", "no", "0"}:
        return {"ssl": False}
    if raw in {"require", "on", "true", "yes", "1"}:
        return {"ssl": True}
    _LOG.warning("Unknown DATABASE_SSL=%r — using URL sslmode only", ssl_mode)
    return {}


def redact_safe_db_message(msg: str) -> str:
    msg = msg.strip().replace("\n", " ")
    msg = re.sub(r"\bpostgres(?:ql)?://[^\s]+", "[db-url]", msg, flags=re.IGNORECASE)
    if len(msg) > 380:
        msg = msg[:377].rstrip() + "..."
    return msg


def format_user_safe_db_error(exc: BaseException) -> str:
    parts: list[str] = []
    seen: set[int] = set()

    chain: list[BaseException | None] = [exc]
    inner = getattr(exc, "__cause__", None) or getattr(exc, "__context__", None)
    if inner is not None and inner is not exc:
        chain.append(inner)

    for e in chain:
        if e is None:
            continue
        iid = id(e)
        if iid in seen:
            continue
        seen.add(iid)
        parts.append(redact_safe_db_message(f"{e.__class__.__name__}: {e}"))
    out = " | ".join(parts) if parts else "Unknown error"
    return out[:420]


async def create_db_pool(cfg: Settings) -> asyncpg.Pool | None:
    if not cfg.database_url.strip():
        return None
    kwargs: dict = {
        "dsn": cfg.database_url,
        "min_size": 1,
        "max_size": cfg.db_pool_max,
        "command_timeout": 60,
    }
    kwargs.update(_database_ssl_kwarg(cfg.database_ssl))
    return await asyncpg.create_pool(**kwargs)


async def embed_market_text(
    http: httpx.AsyncClient,
    cfg: Settings,
    text: str,
    *,
    for_document: bool = False,
) -> list[float]:
    """1536-dimensional vector for Neon column compatibility (pad/truncate as needed)."""
    if not cfg.google_api_key:
        raise ValueError("GOOGLE_API_KEY required for Gemini embeddings")
    truncated = text.strip()[: cfg.embedding_max_chars]
    tt = "RETRIEVAL_DOCUMENT" if for_document else "RETRIEVAL_QUERY"
    raw = await gemini_embed_text(
        http,
        cfg.google_api_key,
        cfg.gemini_embedding_model,
        truncated,
        output_dimensionality=cfg.embedding_dim,
        task_type=tt,
    )
    if not raw:
        raw = await gemini_embed_text(
            http,
            cfg.google_api_key,
            cfg.gemini_embedding_model,
            truncated,
            output_dimensionality=0,
            task_type=tt,
        )
    if not raw:
        raise RuntimeError("Gemini embedContent returned no vector")
    return normalize_embedding(raw, cfg.embedding_dim)


async def upsert_market_memory(
    pool: asyncpg.Pool,
    *,
    ticker: str,
    price_move_pct: float,
    briefing: str,
    embedding: list[float],
    dim: int,
) -> str | None:
    """
    Inserts into ``market_memory`` using the app schema::

        asset_ticker, news_snippet, sentiment_score, embedding vector(1536)

    ``news_snippet`` stores the briefing text; optionally ``sentiment_score`` holds ``price_move_pct``
    when the column exists (referenced move anchor). Rows with NULL ``embedding`` are skipped in search.
    """
    vec = normalize_embedding(embedding, dim)
    snippet = briefing.strip()[:490_000]
    if snippet and not snippet.startswith("[ContextEngine"):
        snippet = (
            f"[ContextEngine ticker={ticker} move_pct={price_move_pct:.4f}%]\n{snippet}"
        )
    row = await pool.fetchrow(
        """
        INSERT INTO market_memory (asset_ticker, news_snippet, sentiment_score, embedding)
        VALUES ($1, $2, $3, $4::vector)
        RETURNING id::text
        """,
        ticker.upper().strip(),
        snippet,
        None,
        _vector_literal(vec),
    )
    return str(row["id"]) if row and row["id"] is not None else None


async def find_similar_events(
    pool: asyncpg.Pool,
    embedding: list[float],
    *,
    dim: int,
    limit: int = 2,
) -> list[dict]:
    """Top matches by cosine distance (<=>); lower distance = more similar."""
    vec = normalize_embedding(embedding, dim)
    rows = await pool.fetch(
        """
        SELECT id::text AS id,
               asset_ticker AS ticker,
               news_snippet AS briefing,
               embedding <=> $1::vector AS distance
        FROM market_memory
        WHERE embedding IS NOT NULL
        ORDER BY embedding <=> $1::vector
        LIMIT $2
        """,
        _vector_literal(vec),
        limit,
    )
    return [dict(r) for r in rows]


def format_historical_context(matches: list[dict]) -> str:
    if not matches:
        return "No prior similar events found in market_memory."
    lines: list[str] = []
    for i, m in enumerate(matches, 1):
        dist = m.get("distance")
        t = m.get("ticker", "")
        b = (m.get("briefing") or "").strip()
        lines.append(f"### Prior event {i} (ticker: {t}, cosine distance {dist:.4f})\n{b}\n")
    return "\n".join(lines).strip()
