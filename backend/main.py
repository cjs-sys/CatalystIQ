from contextlib import asynccontextmanager
import logging
import re
import warnings
from typing import Any, Literal

import httpx

# LangGraph import chain emits this before we configure logging; hide from container stdout.
warnings.filterwarnings(
    "ignore",
    message=r"The default value of `allowed_objects`",
)
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator

from app.config import settings
from app.graph import build_graph
from app.market_data import fetch_market_snapshot
from database import create_db_pool

TICKER_RE = re.compile(r"^[A-Z0-9.\-]{1,12}$")
_LOG = logging.getLogger(__name__)


def _cors_allow_origins() -> list[str]:
    defaults = ["http://localhost:3000", "http://127.0.0.1:3000"]
    extra = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    merged = defaults + extra
    seen: set[str] = set()
    out: list[str] = []
    for o in merged:
        if o not in seen:
            seen.add(o)
            out.append(o)
    return out


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.http = httpx.AsyncClient(
        timeout=httpx.Timeout(45.0, connect=10.0),
        limits=httpx.Limits(max_connections=20),
    )
    if settings.agent_enabled:
        pool = None
        try:
            pool = await create_db_pool(settings)
        except Exception:
            _LOG.exception(
                "create_db_pool failed — agent stays up without DB persistence.",
            )
        app.state.db_pool = pool
        app.state.graph = build_graph(settings, app.state.http, pool)
    else:
        app.state.db_pool = None
        app.state.graph = None
    yield
    await app.state.http.aclose()
    if getattr(app.state, "db_pool", None) is not None:
        await app.state.db_pool.close()


app = FastAPI(title="CatalystIQ", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_allow_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class OhlcBar(BaseModel):
    date: str = Field(..., min_length=8, max_length=10)
    open: float
    high: float
    low: float
    close: float
    volume: float = 0


BriefingTemplate = Literal["default", "earnings", "macro", "technical"]
YahooRange = Literal["6mo", "1y", "2y", "5y"]


class RunAgentRequest(BaseModel):
    ticker: str = Field(..., min_length=1, examples=["AAPL"])
    price_move_pct: float = Field(default=1.6, examples=[1.6])
    briefing_template: BriefingTemplate = Field(
        default="default",
        description="Shapes Tavily query emphasis and adds an analyst lens to the briefing prompt.",
    )
    yahoo_range: YahooRange = Field(
        default="2y",
        description="Yahoo chart range when the server fetches OHLC (ignored if ohlc is sent).",
    )
    chart_image_base64: str | None = Field(default=None, description="Raw base64 (no data: URL prefix).")
    chart_mime_type: str = Field(default="image/png", examples=["image/png", "image/jpeg"])
    ohlc: list[OhlcBar] | None = Field(
        default=None,
        description="Optional daily bars from GET /market/{ticker} to skip a second Finnhub pull.",
    )
    company_profile: dict[str, Any] | None = Field(
        default=None,
        description="Optional echo from GET /market/{ticker} for richer briefing.",
    )

    @field_validator("ticker")
    @classmethod
    def strip_ticker(cls, v: str) -> str:
        return v.strip().upper()


class HoverPoint(BaseModel):
    date: str
    reason: str


class SignificantSession(BaseModel):
    """Sessions where |1d %| exceeded user move context (from agent graph)."""

    date: str
    daily_return_pct: float = 0.0
    close: float = 0.0


class MarketSnapshotResponse(BaseModel):
    ticker: str
    series: list[dict[str, Any]]
    company_profile: dict[str, Any] | None = None
    error: str | None = None


class RunAgentResponse(BaseModel):
    briefing: str
    hover_points: list[HoverPoint] = []
    significant_sessions: list[SignificantSession] = []
    series: list[dict[str, Any]] = []
    company_profile: dict[str, Any] | None = None
    research_urls: list[str] = []
    memory_persist: str | None = Field(
        default=None,
        description="market_memory row: saved | skipped_* | failed — see memory_persist_detail + logs.",
    )
    memory_persist_detail: str | None = Field(
        default=None,
        description="Sanitized error when memory_persist=failed.",
    )
    state_keys: list[str]


@app.get("/health")
def health(request: Request):
    return {
        "status": "ok",
        "keys_configured": {
            "openrouter": bool(settings.openrouter_api_key),
            "google": bool(settings.google_api_key),
            "finnhub": bool(settings.finnhub_api_key),
            "tavily": bool(settings.tavily_api_key),
            "firecrawl": bool(settings.firecrawl_api_key),
            "database": bool(settings.database_url),
        },
        "openrouter_model": settings.openrouter_model,
        "openrouter_api_base": settings.openrouter_api_base,
        "gemini_model": settings.gemini_model,
        "gemini_embedding_model": settings.gemini_embedding_model,
        "embedding_dim": settings.embedding_dim,
        "database_ssl": settings.database_ssl or "auto",
        "tavily_max_urls": settings.tavily_max_urls,
        "tavily_hover_per_date": bool(settings.tavily_api_key) and settings.tavily_hover_per_date,
        "agent_enabled": settings.agent_enabled,
        "agent_ready": bool(getattr(request.app.state, "graph", None)),
        "database_pool": bool(getattr(request.app.state, "db_pool", None)),
    }


@app.get("/market/{ticker}", response_model=MarketSnapshotResponse)
async def market_snapshot(
    ticker: str,
    request: Request,
    yahoo_range: YahooRange = Query("2y", alias="range"),
):
    t = ticker.strip().upper()
    if not TICKER_RE.match(t):
        raise HTTPException(status_code=400, detail="Invalid ticker format")
    series, profile, err = await fetch_market_snapshot(
        request.app.state.http,
        settings.finnhub_api_key,
        t,
        yahoo_range=yahoo_range,
    )
    return MarketSnapshotResponse(ticker=t, series=series, company_profile=profile, error=err)


@app.post("/agent/run", response_model=RunAgentResponse)
async def run_agent(body: RunAgentRequest, request: Request):
    if not settings.agent_enabled or request.app.state.graph is None:
        raise HTTPException(
            status_code=503,
            detail=(
                "Agent is off (AGENT_ENABLED=false). Set AGENT_ENABLED=true and restart "
                "to run briefings and use external APIs."
            ),
        )
    t = body.ticker.upper().strip()
    client_ohlc = [row.model_dump() for row in body.ohlc] if body.ohlc else None
    payload = {
        "ticker": t,
        "asset": t,
        "price_move_pct": body.price_move_pct,
        "briefing_template": body.briefing_template,
        "yahoo_range": body.yahoo_range,
        "chart_image_base64": body.chart_image_base64,
        "chart_mime_type": body.chart_mime_type,
        "client_ohlc": client_ohlc,
        "company_profile": body.company_profile,
    }
    out = await request.app.state.graph.ainvoke(payload)
    hps: list[HoverPoint] = []
    for hp in out.get("hover_points") or []:
        if isinstance(hp, dict) and hp.get("date") and hp.get("reason"):
            hps.append(
                HoverPoint(date=str(hp["date"])[:10], reason=str(hp["reason"])[:400])
            )
    sigs: list[SignificantSession] = []
    for row in out.get("significant_sessions") or []:
        if not isinstance(row, dict) or not row.get("date"):
            continue
        try:
            dp = float(row.get("daily_return_pct") or 0)
        except (TypeError, ValueError):
            dp = 0.0
        try:
            cl = float(row.get("close") or 0)
        except (TypeError, ValueError):
            cl = 0.0
        sigs.append(
            SignificantSession(
                date=str(row["date"])[:10],
                daily_return_pct=dp,
                close=cl,
            )
        )
    series_out = out.get("daily_series") or []
    max_series_reply = 1400  # aligns with longest Yahoo slice (~5y daily)
    if isinstance(series_out, list) and len(series_out) > max_series_reply:
        series_out = series_out[-max_series_reply:]
    prof = out.get("company_profile")
    if not isinstance(prof, dict):
        prof = None
    raw_urls = out.get("research_urls") or []
    research_urls: list[str] = []
    if isinstance(raw_urls, list):
        for u in raw_urls:
            if isinstance(u, str) and u.startswith(("http://", "https://")):
                research_urls.append(u)
    mp = out.get("memory_persist")
    memory_persist = str(mp) if isinstance(mp, str) else None
    md = out.get("memory_persist_detail")
    memory_detail = str(md).strip() if isinstance(md, str) and md.strip() else None
    return RunAgentResponse(
        briefing=out.get("briefing", ""),
        hover_points=hps,
        significant_sessions=sigs,
        series=series_out,
        company_profile=prof,
        research_urls=research_urls,
        memory_persist=memory_persist,
        memory_persist_detail=memory_detail,
        state_keys=sorted(out.keys()),
    )
