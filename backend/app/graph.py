"""LangGraph: market data → discovery → extraction → memory → reasoning → trajectory notes → persist."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import Any, TypedDict

import asyncpg
import httpx
from langgraph.graph import END, StateGraph

from app.config import Settings
from app.integrations import (
    firecrawl_scrape_markdown,
    gemini_describe_chart,
    openrouter_chat,
    openrouter_chat_json,
    openrouter_chat_url,
    tavily_search,
    truncate,
)
from app.market_data import (
    fetch_market_snapshot,
    rows_with_daily_return,
    summarize_series_for_vision,
)
from database import (
    embed_market_text,
    find_similar_events,
    format_historical_context,
    format_user_safe_db_error,
    upsert_market_memory,
)

_LOG = logging.getLogger(__name__)

# When the UI sends OHLC, keep the full series (up to this cap) so the API response and chart
# stay aligned with what the user loaded. Never take only a leading slice — that drops recent
# history (e.g. first 400 rows ≈ oldest ~1.5y of a 5y window).
_MAX_CLIENT_OHLC_ROWS = 2000

class AgentState(TypedDict, total=False):
    ticker: str
    asset: str
    price_move_pct: float
    briefing_template: str
    yahoo_range: str
    chart_image_base64: str | None
    chart_mime_type: str
    client_ohlc: list[dict[str, Any]] | None
    daily_series: list[dict[str, Any]]
    #: Sessions where |day-over-day %| > price_move_pct (user move context); drives Tavily + briefing scope.
    significant_sessions: list[dict[str, Any]]
    company_profile: dict[str, Any] | None
    research_urls: list[str]
    tavily_snippets: list[str]
    extracted_markdown: list[str]
    vision_summary: str
    historical_context: str
    briefing: str
    hover_points: list[dict[str, Any]]
    memory_persist: str
    memory_persist_detail: str


TEMPLATE_QUERY_EXTRA: dict[str, str] = {
    "default": "",
    "earnings": (
        "earnings EPS revenue guidance analyst estimates surprise forward outlook "
        "margins conference call SEC filing"
    ),
    "macro": (
        "Federal Reserve interest rates inflation Treasury yields sector rotation "
        "macro risk sentiment VIX commodity dollar liquidity"
    ),
    "technical": (
        "support resistance breakout breakdown volume gap moving average RSI momentum "
        "swing trading institutional flow chart pattern"
    ),
}

def _compress_excerpt_for_hover(text: str, max_chars: int = 230) -> str:
    one_line = " ".join(text.split())
    if len(one_line) <= max_chars:
        return one_line
    cut = one_line[: max_chars - 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return f"{cut}…"


def _general_hover_fallback(bar: dict[str, Any], ticker: str) -> str:
    """Tape-grounded line when dated search returned no usable snippet and the LLM had nothing."""
    sym = (ticker or "").strip().upper() or "Ticker"
    try:
        pct = float(bar.get("daily_return_pct") or 0)
    except (TypeError, ValueError):
        pct = 0.0
    bits: list[str] = [f"{sym} {pct:+.1f}% vs prior close."]
    ir = bar.get("intraday_range_pct")
    if isinstance(ir, (int, float)) and ir > 0.05:
        bits.append(f"~{ir:.1f}% intraday range vs close.")
    gv = bar.get("gap_vs_prev_close_pct")
    if isinstance(gv, (int, float)) and abs(gv) > 0.05:
        bits.append(f"Open gap vs prior ~{gv:+.1f}%.")
    vv = bar.get("volume_vs_prior_pct")
    if isinstance(vv, (int, float)) and abs(vv) > 12:
        bits.append(f"Volume ~{vv:+.0f}% vs prior session.")
    ap = abs(pct)
    if ap >= 5.0:
        bits.append(
            "Large prints usually pair a concrete headline (earnings, guidance, M&A, legal/regulatory) "
            "with sector/market beta when nothing surfaces for that exact session."
        )
    elif ap >= 2.0:
        bits.append(
            "Often a blend of name-level news, peer read-through, ETF/sector flows, and broad market tone."
        )
    else:
        bits.append("Smaller day moves often track routine flow, light headlines, and sector correlation.")
    s = " ".join(bits)
    return s[:280]


async def _fetch_per_date_tavily_for_hover(
    http: httpx.AsyncClient,
    cfg: Settings,
    *,
    ticker: str,
    company_label: str,
    briefing_template: str,
    dates: list[str],
) -> dict[str, str]:
    """One Tavily query per session date to anchor hover copy (runs before hover LLM)."""
    if not cfg.tavily_hover_per_date or not (cfg.tavily_api_key or "").strip() or not dates:
        return {}
    sym = ticker.strip().upper() or ticker
    label = (company_label or sym).strip() or sym
    extra = TEMPLATE_QUERY_EXTRA.get(briefing_template, TEMPLATE_QUERY_EXTRA["default"]).strip()
    max_r = max(1, min(cfg.tavily_hover_max_results, 8))
    cap = max(200, cfg.tavily_hover_excerpt_chars_per_date)
    conc = max(1, min(cfg.tavily_hover_max_concurrent, 8))
    sem = asyncio.Semaphore(conc)

    async def fetch_one(iso_d: str) -> tuple[str, str]:
        async with sem:
            try:
                spoken = datetime.strptime(iso_d, "%Y-%m-%d").strftime("%B %d, %Y")
            except ValueError:
                spoken = iso_d
            q_parts = [
                f'"{label}"',
                sym,
                "stock",
                "news",
                iso_d,
                spoken,
                "why shares moved catalyst earnings analyst SEC ratings headlines",
            ]
            if extra:
                q_parts.append(extra)
            q = truncate(" ".join(q_parts), 1150)
            merged = ""
            try:
                data = await tavily_search(http, cfg.tavily_api_key, q, max_results=max_r)
                snip: list[str] = []
                for row in data.get("results") or []:
                    c = row.get("content")
                    if isinstance(c, str) and c.strip():
                        snip.append(truncate(c.strip(), 450))
                merged = "\n---\n".join(snip)
            except Exception as exc:
                _LOG.info("Hover-date Tavily failed for %s on %s: %s", sym, iso_d, exc)
            return iso_d, truncate(merged, cap)

    pairs = await asyncio.gather(*(fetch_one(d) for d in dates))
    return dict(pairs)


def heuristic_hover_points(
    rows: list[dict[str, Any]],
    *,
    ticker: str = "",
    max_points: int = 16,
    min_abs_pct: float = 1.0,
    date_excerpts: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """
    Chart trajectory labels without a second LLM call when OpenRouter is skipped or fails.
    Picks the largest single-day moves, then orders by date (oldest to newest among chosen).
    """
    if not rows:
        return []
    scored: list[tuple[float, dict[str, Any]]] = []
    for r in rows:
        try:
            p = float(r.get("daily_return_pct") or 0)
        except (TypeError, ValueError):
            p = 0.0
        scored.append((abs(p), r))
    scored.sort(key=lambda x: x[0], reverse=True)
    picked_rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _, r in scored:
        d = str(r.get("date", ""))[:10]
        if not d or d in seen:
            continue
        try:
            p = float(r.get("daily_return_pct") or 0)
        except (TypeError, ValueError):
            p = 0.0
        if abs(p) < min_abs_pct:
            continue
        seen.add(d)
        picked_rows.append(r)
        if len(picked_rows) >= max_points:
            break
    if not picked_rows:
        seen.clear()
        for _, r in scored[:max_points]:
            d = str(r.get("date", ""))[:10]
            if d and d not in seen:
                seen.add(d)
                picked_rows.append(r)
    picked_rows.sort(key=lambda x: str(x.get("date", "")))
    dex = date_excerpts or {}
    out: list[dict[str, Any]] = []
    for r in picked_rows:
        d = str(r.get("date", ""))[:10]
        if not d:
            continue
        raw = (dex.get(d) or "").strip()
        if raw:
            reason = _compress_excerpt_for_hover(raw, 240)
        else:
            reason = _general_hover_fallback(r, ticker)
        out.append({"date": d, "reason": reason})
    return out[:max_points]


TEMPLATE_LENS: dict[str, str] = {
    "default": "",
    "earnings": (
        "Prioritize earnings quality, guidance vs expectations, margin drivers, and "
        "revision narratives. Tie moves to sourced fundamental items; avoid unrelated macro "
        "unless clearly linked in the corpus."
    ),
    "macro": (
        "Prioritize cross-asset and macro channels (rates, inflation, liquidity, sector beta) "
        "that plausibly explain tape + news. Note when micro-fundamentals are thin in sources."
    ),
    "technical": (
        "Prioritize price/volume structure, levels, and positioning-style explanations that "
        "are consistent with the tape summary; treat unsourced narratives cautiously."
    ),
}


def _sessions_above_move_threshold(
    series: list[dict[str, Any]],
    threshold_pct: float,
    *,
    max_scan: int = 2000,
    cap_events: int = 14,
) -> list[dict[str, Any]]:
    """
    Trading days where |close vs prior close %| is strictly greater than threshold_pct.

    Used to scope Tavily + briefing to user "move context" (magnitude filter).
    """
    if threshold_pct <= 0 or not series:
        return []
    cap = min(len(series), max_scan)
    with_ret = rows_with_daily_return(series, max_rows=max(cap, 3))
    cand: list[dict[str, Any]] = []
    for r in with_ret:
        try:
            p = float(r.get("daily_return_pct") or 0)
        except (TypeError, ValueError):
            p = 0.0
        if abs(p) > threshold_pct:
            cand.append(r)
    cand.sort(
        key=lambda r: abs(float(r.get("daily_return_pct") or 0.0)),
        reverse=True,
    )
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for r in cand:
        d = str(r.get("date", ""))[:10]
        if not d or d in seen:
            continue
        seen.add(d)
        try:
            dp = float(r.get("daily_return_pct") or 0)
        except (TypeError, ValueError):
            dp = 0.0
        try:
            cl = float(r.get("close", 0) or 0)
        except (TypeError, ValueError):
            cl = 0.0
        out.append({"date": d, "daily_return_pct": dp, "close": cl})
        if len(out) >= cap_events:
            break
    return out


def _semantic_probe(state: AgentState, max_tech: int = 2800, max_news: int = 7000) -> str:
    parts: list[str] = []
    sig = state.get("significant_sessions") or []
    thr = float(state.get("price_move_pct") or 0.0)
    if isinstance(sig, list) and sig and thr > 0:
        ds = ", ".join(str(s.get("date", ""))[:10] for s in sorted(sig, key=lambda x: str(x.get("date", "")))[:10])
        parts.append(f"NOTABLE MOVE DATES (|1d %| > {thr:.2f}%): {ds}")
    v = (state.get("vision_summary") or "").strip()
    if v:
        parts.append(f"TECHNICAL CONTEXT:\n{truncate(v, max_tech)}")
    news = "\n".join(state.get("extracted_markdown") or [])
    if news.strip():
        parts.append(f"MARKET NEWS / ARTICLES:\n{truncate(news, max_news)}")
    return "\n\n".join(parts).strip() or "empty context"


def build_graph(cfg: Settings, http: httpx.AsyncClient, pool: asyncpg.Pool | None):
    max_urls = max(1, min(cfg.tavily_max_urls, 8))

    async def market_context_node(state: AgentState) -> AgentState:
        client = state.get("client_ohlc")
        if isinstance(client, list) and len(client) > 0:
            normalized: list[dict[str, Any]] = []
            for row in client[:_MAX_CLIENT_OHLC_ROWS]:
                if not isinstance(row, dict):
                    continue
                try:
                    normalized.append(
                        {
                            "date": str(row.get("date", ""))[:10],
                            "open": float(row.get("open", 0)),
                            "high": float(row.get("high", 0)),
                            "low": float(row.get("low", 0)),
                            "close": float(row.get("close", 0)),
                            "volume": float(row.get("volume", 0)),
                        }
                    )
                except (TypeError, ValueError):
                    continue
            normalized.sort(key=lambda r: r["date"])
            return {
                **state,
                "daily_series": normalized,
                "company_profile": state.get("company_profile"),
            }
        ticker = state.get("ticker") or state.get("asset", "")
        yr = str(state.get("yahoo_range") or "2y").strip()
        if yr not in ("6mo", "1y", "2y", "5y"):
            yr = "2y"
        series, profile, err = await fetch_market_snapshot(
            http,
            cfg.finnhub_api_key or "",
            ticker,
            yahoo_range=yr,
        )
        if err:
            return {**state, "daily_series": [], "company_profile": None}
        return {**state, "daily_series": series, "company_profile": profile}

    async def run_vision(state: AgentState) -> dict:
        b64 = state.get("chart_image_base64")
        mime = state.get("chart_mime_type") or "image/png"
        series = state.get("daily_series") or []
        if b64 and cfg.google_api_key:
            text = await gemini_describe_chart(
                http, cfg.google_api_key, cfg.gemini_model, b64, mime
            )
            base = text or "Gemini returned no usable chart description."
            if series:
                base += "\n\n" + summarize_series_for_vision(series)
            return {"vision_summary": base}
        if series:
            return {
                "vision_summary": summarize_series_for_vision(series)
                + " (no uploaded chart; daily tape summary only.)"
            }
        if not cfg.google_api_key:
            return {
                "vision_summary": "No chart image, no price series, or GOOGLE_API_KEY missing for Gemini."
            }
        return {"vision_summary": "No chart image and no price series; technical context omitted."}

    async def run_research(state: AgentState) -> dict:
        series = state.get("daily_series") or []
        thresh = float(state.get("price_move_pct") or 0.0)
        sig = _sessions_above_move_threshold(series, thresh) if thresh > 0 else []

        if not cfg.tavily_api_key:
            return {
                "research_urls": [],
                "tavily_snippets": ["Tavily skipped: TAVILY_API_KEY not set."],
                "significant_sessions": sig,
            }
        ticker = state.get("ticker") or state.get("asset", "")
        bt = str(state.get("briefing_template") or "default").strip() or "default"
        extra = TEMPLATE_QUERY_EXTRA.get(bt, TEMPLATE_QUERY_EXTRA["default"])
        if thresh > 0 and sig:
            dates = " ".join(s["date"] for s in sorted(sig, key=lambda x: x["date"]))
            base = (
                f"{ticker} stock news catalyst headlines around {dates} "
                f"large single-day price move more than {thresh:.2f}% volatility earnings SEC"
            )
        elif thresh > 0:
            base = (
                f"{ticker} stock breaking news catalysts volatility "
                f"(context: no session in window exceeded {thresh:.2f}% absolute daily move)"
            )
        else:
            base = (
                f"{ticker} breaking news market movers financial markets "
                f"volatility catalyst reasons price move approximately {thresh:.2f}%"
            )
        query = truncate(f"{base} {extra}".strip() if extra else base, 1200)
        try:
            data = await tavily_search(http, cfg.tavily_api_key, query, max_results=max_urls)
        except Exception:
            return {
                "research_urls": [],
                "tavily_snippets": ["Tavily search failed."],
                "significant_sessions": sig,
            }
        urls: list[str] = []
        snippets: list[str] = []
        for row in data.get("results") or []:
            u = row.get("url")
            if isinstance(u, str) and u.startswith(("http://", "https://")):
                urls.append(u)
            c = row.get("content")
            if isinstance(c, str) and c.strip():
                snippets.append(truncate(c, 450))
            if len(urls) >= max_urls:
                break
        return {
            "research_urls": urls[:max_urls],
            "tavily_snippets": snippets[:max_urls]
            if snippets
            else ["No Tavily result snippets returned."],
            "significant_sessions": sig,
        }

    async def discovery_node(state: AgentState) -> AgentState:
        vision_patch, research_patch = await asyncio.gather(
            run_vision(state),
            run_research(state),
        )
        return {**state, **vision_patch, **research_patch}

    async def extraction_node(state: AgentState) -> AgentState:
        if not cfg.firecrawl_api_key:
            fb: list[str] = []
            for s in state.get("tavily_snippets") or []:
                fb.append(f"(Tavily excerpt only) {s}")
            return {
                **state,
                "extracted_markdown": fb
                if fb
                else ["Firecrawl skipped: FIRECRAWL_API_KEY not set."],
            }
        urls = (state.get("research_urls") or [])[:max_urls]
        if not urls:
            out: list[str] = []
            for s in state.get("tavily_snippets") or []:
                out.append(truncate(str(s), 2000))
            return {**state, "extracted_markdown": out or ["Nothing to extract."]}

        async def scrape_one(url: str) -> tuple[str, str | None]:
            try:
                md = await firecrawl_scrape_markdown(http, cfg.firecrawl_api_key, url)
                return url, md
            except Exception:
                return url, None

        pairs = await asyncio.gather(*(scrape_one(u) for u in urls))

        assembled: list[str] = []
        for url, md in pairs:
            if md and md.strip():
                assembled.append(f"## Source\n{url}\n\n{truncate(md, 3800)}")
            else:
                assembled.append(f"## Source\n{url}\n\n(Firecrawl did not return markdown.)")

        return {**state, "extracted_markdown": assembled}

    async def retrieve_memory_node(state: AgentState) -> AgentState:
        if pool is None or not cfg.google_api_key.strip():
            return {
                **state,
                "historical_context": "Database or GOOGLE_API_KEY unavailable; skipping memory retrieval.",
            }
        try:
            probe = _semantic_probe(state)
            emb = await embed_market_text(http, cfg, probe, for_document=False)
            hits = await find_similar_events(pool, emb, dim=cfg.embedding_dim, limit=2)
            return {
                **state,
                "historical_context": format_historical_context(hits),
            }
        except Exception:
            return {**state, "historical_context": "Historical context lookup failed (embed or DB)."}

    async def reasoning_node(state: AgentState) -> AgentState:
        tech = truncate(state.get("vision_summary") or "", 4200)
        news_block = "\n\n---\n\n".join(state.get("extracted_markdown") or [])
        news_block = truncate(news_block, 8500)
        ticker = state.get("ticker") or state.get("asset", "")
        pct = float(state.get("price_move_pct") or 0.0)
        hist = (state.get("historical_context") or "").strip()
        prof = state.get("company_profile")
        prof_line = ""
        if isinstance(prof, dict) and prof.get("name"):
            prof_line = (
                f"Company: {prof.get('name')} | Sector: {prof.get('sector')} | "
                f"Industry: {prof.get('industry')} | Mkt cap: {prof.get('market_cap')} | P/E: {prof.get('pe_ratio')}\n"
                f"Summary: {truncate(prof.get('description') or '', 750)}\n\n"
            )
        series = state.get("daily_series") or []
        flagged_raw = state.get("significant_sessions")
        flagged: list[dict[str, Any]] = (
            [x for x in flagged_raw if isinstance(x, dict) and x.get("date")]
            if isinstance(flagged_raw, list)
            else []
        )
        tape = ""
        latest_session_line = ""
        flagged_block = ""
        if pct > 0 and flagged:
            lines = "\n".join(
                f"- **{s['date']}**: {float(s.get('daily_return_pct', 0)):+.2f}% vs prior close "
                f"(close {float(s.get('close', 0)):g})"
                for s in sorted(flagged, key=lambda x: str(x.get("date", "")))
            )
            flagged_block = (
                f"## Sessions exceeding user move context (|1d %| > {pct:.2f}%)\n"
                f"Tavily discovery was steered toward these calendar dates. "
                f"Your briefing must **focus causal reasoning on these instances only**—use a dated "
                f"subsection per row below; do not narrate unrelated sessions except one short bridge "
                f"sentence if needed.\n\n"
                f"{lines}\n\n"
            )
        elif pct > 0:
            flagged_block = (
                f"## Move context filter\n"
                f"The user move threshold is **>{pct:.2f}%** (|day-over-day close vs prior|), but **no** "
                f"session in the scanned window exceeded it. State that clearly up front, then analyze "
                f"only the **largest-magnitude** days in the recent tape table (still use explicit dates).\n\n"
            )
        if series:
            with_ret = rows_with_daily_return(series, max_rows=40)
            if with_ret:
                last = with_ret[-1]
                latest_session_line = (
                    f"**Latest session in series (for comparison only):** {last['date']} "
                    f"closed {last['daily_return_pct']:+.2f}% vs prior session.\n"
                )
                tail = with_ret[-25:] if not (pct > 0 and flagged) else with_ret[-12:]
                tape = "**Recent daily moves (date, close, day % vs prior):**\n"
                tape += "\n".join(
                    f"- {r['date']}: close {r['close']} ({r['daily_return_pct']:+.2f}%)"
                    for r in tail
                )
                if pct > 0 and flagged:
                    tape += "\n\n_(Tail shown for context; briefing scope remains the flagged sessions above.)_"
        bt = str(state.get("briefing_template") or "default").strip() or "default"
        lens = TEMPLATE_LENS.get(bt, TEMPLATE_LENS["default"])
        lens_block = (
            f"\n\n## Analyst lens (user-selected: {bt})\n{lens}\n"
            if lens
            else ""
        )
        system = (
            "You are CatalystIQ's market intelligence synthesizer (PRD). "
            "Combine technical/chart cues with scraped news narratives. "
            "Use **Historical Context** only as analogous background—do not treat it as factual for the "
            "current moment unless it clearly reinforces cited sources. "
            "When the user block includes **Sessions exceeding user move context**, you must organize the "
            "briefing around those dated instances only (one dated section per session in that list). "
            "When it says no session exceeded the threshold, follow that section’s instructions. "
            "The user-selected move context percentage defines the magnitude filter for which sessions "
            "were flagged—not necessarily the latest print. "
            "Produce a 'Contextual Briefing': causal hypotheses, timelines if visible, "
            "and uncertainties. Ban investment advice and definitive buy/sell language. "
            "Structured markdown with headings."
        )
        user = (
            (
                f"Ticker: **{ticker}**\n"
                f"**User move context (magnitude filter):** sessions with |1d %| **>** {pct:.2f}% are flagged "
                f"for research and briefing scope (strict inequality).\n"
            )
            if pct > 0
            else (
                f"Ticker: **{ticker}**\n"
                f"**User move context:** not set to a positive filter—use the full tape and corpus below "
                f"without a magnitude gate.\n"
            )
        ) + (
            f"{latest_session_line}"
            f"{flagged_block}"
            f"{lens_block}"
            f"{prof_line}"
            "## Technical (vision / tape summary)\n"
            f"{tech}\n\n"
            "## Recent daily price table\n"
            f"{tape or '(no series)'}\n\n"
            "## News & extracted articles (markdown)\n"
            f"{news_block}\n\n"
            "## Historical Context\n"
            f"{hist}\n\n"
            "If flagged sessions exist above, synthesize probable drivers **for those dates only**, "
            "citing the article corpus; if none exceeded the threshold, follow the move-filter section "
            "then tie claims to sources. Note when technicals contradict or align with narratives."
        )
        if not cfg.openrouter_api_key:
            return {
                **state,
                "briefing": truncate(
                    f"(OpenRouter disabled) Fallback raw context:\n\n{user}",
                    8000,
                ),
            }
        chat_url = openrouter_chat_url(cfg.openrouter_api_base)
        text, llm_err = await openrouter_chat(
            http,
            cfg.openrouter_api_key,
            chat_url,
            cfg.openrouter_model,
            system,
            user,
            http_referer=cfg.openrouter_http_referer,
            app_name=cfg.openrouter_app_name,
            total_token_budget=cfg.openrouter_total_token_budget,
            buffer_tokens=cfg.openrouter_budget_buffer_tokens,
            completion_ceiling=cfg.openrouter_completion_ceiling_briefing,
            min_completion_tokens=cfg.openrouter_min_completion_tokens,
            max_rate_limit_retries=cfg.openrouter_rate_limit_retries,
            retry_base_delay_sec=cfg.openrouter_rate_limit_retry_base_sec,
            min_rate_limit_wait_sec=cfg.openrouter_rate_limit_min_wait_sec,
        )
        if text:
            br = text
        elif llm_err:
            br = (
                "**OpenRouter could not complete the briefing.**\n\n"
                f"{truncate(llm_err, 900)}\n\n"
                "*If you see HTTP 429:* widen spacing (`OPENROUTER_DELAY_BEFORE_SECOND_CALL_SEC`), "
                "set `OPENROUTER_SKIP_HOVER_LLM=true` to drop the second API call, or wait and retry."
            )
        else:
            br = "OpenRouter returned no briefing text; inspect upstream payloads or API errors."
        return {**state, "briefing": br}

    async def annotate_trajectory_node(state: AgentState) -> AgentState:
        series = state.get("daily_series") or []
        briefing = (state.get("briefing") or "").strip()
        snippets = "\n".join(state.get("tavily_snippets") or [])
        ticker = (state.get("ticker") or state.get("asset") or "").strip()
        if not series or not briefing:
            return {**state, "hover_points": []}
        thr = float(state.get("price_move_pct") or 0.0)
        sig_raw = state.get("significant_sessions") or []
        allowed: set[str] = set()
        if thr > 0 and isinstance(sig_raw, list) and sig_raw:
            allowed = {
                str(s.get("date", ""))[:10]
                for s in sig_raw
                if isinstance(s, dict) and str(s.get("date", ""))[:10]
            }
        max_scan = min(len(series), 2000)
        wide = rows_with_daily_return(series, max_rows=max_scan)
        with_ret: list[dict[str, Any]]
        if allowed:
            narrowed = [r for r in wide if str(r.get("date", ""))[:10] in allowed]
            if narrowed:
                narrowed.sort(key=lambda r: str(r.get("date", "")))
                with_ret = narrowed
            else:
                with_ret = rows_with_daily_return(series, max_rows=46)
        else:
            with_ret = rows_with_daily_return(series, max_rows=46)

        def limit_bars_for_hover(bars: list[dict[str, Any]], cap: int) -> list[dict[str, Any]]:
            if len(bars) <= cap:
                return bars
            scored = sorted(
                bars,
                key=lambda r: abs(float(r.get("daily_return_pct") or 0)),
                reverse=True,
            )[:cap]
            scored.sort(key=lambda r: str(r.get("date", "")))
            return scored

        scoped_to_flags = bool(allowed) and bool(with_ret) and all(
            str(r.get("date", ""))[:10] in allowed for r in with_ret
        )
        hover_bars = with_ret if scoped_to_flags else limit_bars_for_hover(with_ret, 18)

        bt = str(state.get("briefing_template") or "default").strip() or "default"
        prof = state.get("company_profile")
        company_label = ticker.strip().upper() or ticker
        if isinstance(prof, dict):
            nm = str(prof.get("name") or "").strip()
            if nm:
                company_label = nm

        hover_dates_ordered: list[str] = []
        hover_seen: set[str] = set()
        for b in hover_bars:
            ds = str(b.get("date", ""))[:10]
            if ds and ds not in hover_seen:
                hover_seen.add(ds)
                hover_dates_ordered.append(ds)

        date_ctx = await _fetch_per_date_tavily_for_hover(
            http,
            cfg,
            ticker=ticker,
            company_label=company_label,
            briefing_template=bt,
            dates=hover_dates_ordered,
        )

        if not cfg.openrouter_api_key or cfg.openrouter_skip_hover_llm:
            return {
                **state,
                "hover_points": heuristic_hover_points(
                    hover_bars,
                    ticker=ticker,
                    date_excerpts=date_ctx,
                ),
            }
        await asyncio.sleep(max(0.0, cfg.openrouter_delay_before_second_call_sec))
        chat_url = openrouter_chat_url(cfg.openrouter_api_base)
        lens = TEMPLATE_LENS.get(bt, TEMPLATE_LENS["default"])
        excerpts_nonempty = {
            d: t for d, t in date_ctx.items() if isinstance(t, str) and t.strip()
        }
        excerpts_for_llm = {d: truncate(t, 480) for d, t in excerpts_nonempty.items()}
        payload: dict[str, Any] = {
            "ticker": ticker,
            "briefing_template": bt,
            "analyst_lens": lens,
            "move_threshold_pct": thr,
            "bars": hover_bars,
            "news_excerpts": truncate(snippets, 3400),
            "briefing_excerpt": truncate(briefing, 4200),
            "per_date_search_excerpts": excerpts_for_llm,
            "dates_with_dated_web_search": hover_dates_ordered,
        }
        system = (
            "Return ONLY valid JSON: {\"points\":[{\"date\":\"YYYY-MM-DD\",\"reason\":\"...\"}]} — "
            "no markdown fences or text outside the JSON object.\n"
            "You are writing chart hover tooltips. The array `points` MUST have **exactly** len(payload['bars']) "
            "entries, **in the same order** as `bars` (oldest trading day first). Each `date` must match that row; "
            "do not add or drop days.\n"
            "Each `reason`: a single sentence, max 220 characters. **First priority:** for that row's `date`, "
            "if `per_date_search_excerpts[date]` exists in the JSON payload, base the sentence primarily on that "
            "dated web snippet (names, numbers, events) and tie it to the bar's signed `daily_return_pct` / tape "
            "fields. **Second:** use `news_excerpts` / `briefing_excerpt` if they clearly reference that date. "
            "Be as specific as the text allows (proper nouns, KPIs, institutions, filings).\n"
            "If there is **no** excerpt for that date in `per_date_search_excerpts` and nothing else dated "
            "applies, write one cautious sentence that (a) states the tape move using bar fields and ticker "
            "and (b) gives a **general** but honest driver menu (e.g. earnings/guidance, sector ETF flows, macro "
            "tape, positioning) without claiming a specific headline you did not see.\n"
            "Ban vague standalone phrases such as: 'macro headwinds', 'risk-off', 'sentiment', 'positioning', "
            "'volatility', 'mixed signals', 'uncertainty' — unless the same sentence also cites a concrete fact "
            "from the snippets or briefing (instrument, level, institution, dated event).\n"
            "When `analyst_lens` is non-empty in the payload JSON, weight explanations toward that lens without "
            "contradicting sources.\n"
            "Never assert illegal inside information; use 'Reported:' / 'Sources suggest' only when the cited "
            "text supports it."
        )
        user = json.dumps(payload, default=str)
        parsed = await openrouter_chat_json(
            http,
            cfg.openrouter_api_key,
            chat_url,
            cfg.openrouter_model,
            system,
            user,
            http_referer=cfg.openrouter_http_referer,
            app_name=cfg.openrouter_app_name,
            total_token_budget=cfg.openrouter_total_token_budget,
            buffer_tokens=cfg.openrouter_budget_buffer_tokens,
            completion_ceiling=cfg.openrouter_completion_ceiling_json,
            min_completion_tokens=640,
            max_rate_limit_retries=cfg.openrouter_rate_limit_retries,
            retry_base_delay_sec=cfg.openrouter_rate_limit_retry_base_sec,
            min_rate_limit_wait_sec=cfg.openrouter_rate_limit_min_wait_sec,
        )
        points: list[dict[str, Any]] = []
        if isinstance(parsed, dict):
            raw_pts = parsed.get("points")
            if isinstance(raw_pts, list):
                for p in raw_pts:
                    if not isinstance(p, dict):
                        continue
                    d = str(p.get("date", ""))[:10]
                    r = str(p.get("reason", "")).strip()[:220]
                    if d and r:
                        points.append({"date": d, "reason": r})
        by_date: dict[str, str] = {p["date"]: p["reason"] for p in points if p.get("date") and p.get("reason")}
        merged: list[dict[str, Any]] = []
        for bar in hover_bars:
            d = str(bar.get("date", ""))[:10]
            if not d:
                continue
            rsn = (by_date.get(d) or "").strip()
            if not rsn:
                dated = (date_ctx.get(d) or "").strip()
                if dated:
                    rsn = _compress_excerpt_for_hover(dated, 240)
                else:
                    rsn = _general_hover_fallback(bar, ticker)
            merged.append({"date": d, "reason": rsn[:280]})
        if not merged:
            merged = heuristic_hover_points(
                hover_bars,
                ticker=ticker,
                date_excerpts=date_ctx,
            )
        return {**state, "hover_points": merged[:24]}

    async def persist_node(state: AgentState) -> AgentState:
        br = (state.get("briefing") or "").strip()
        ticker = state.get("ticker") or state.get("asset", "")
        pct = float(state.get("price_move_pct") or 0.0)
        if pool is None:
            _LOG.warning(
                "market_memory not saved: no database pool "
                "(DATABASE_URL empty or pool failed to start).",
            )
            return {**state, "memory_persist": "skipped_no_database"}
        if not cfg.google_api_key.strip():
            _LOG.warning(
                "market_memory not saved: GOOGLE_API_KEY unset (embeddings required).",
            )
            return {**state, "memory_persist": "skipped_no_embeddings_key"}
        if not br:
            _LOG.warning("market_memory not saved: empty briefing text.")
            return {**state, "memory_persist": "skipped_empty_briefing"}
        try:
            doc_emb = await embed_market_text(http, cfg, br, for_document=True)
            await upsert_market_memory(
                pool,
                ticker=ticker,
                price_move_pct=pct,
                briefing=br,
                embedding=doc_emb,
                dim=cfg.embedding_dim,
            )
        except Exception as exc:
            _LOG.exception(
                "market_memory insert failed "
                "(Neon/pgvector/asyncpg/ssl — see DATABASE_URL sslmode vs DATABASE_SSL).",
            )
            return {
                **state,
                "memory_persist": "failed",
                "memory_persist_detail": format_user_safe_db_error(exc),
            }
        return {**state, "memory_persist": "saved"}

    g = StateGraph(AgentState)
    g.add_node("market_context", market_context_node)
    g.add_node("discovery", discovery_node)
    g.add_node("extraction", extraction_node)
    g.add_node("retrieve_memory", retrieve_memory_node)
    g.add_node("reasoning", reasoning_node)
    g.add_node("annotate_trajectory", annotate_trajectory_node)
    g.add_node("persist", persist_node)
    g.set_entry_point("market_context")
    g.add_edge("market_context", "discovery")
    g.add_edge("discovery", "extraction")
    g.add_edge("extraction", "retrieve_memory")
    g.add_edge("retrieve_memory", "reasoning")
    g.add_edge("reasoning", "annotate_trajectory")
    g.add_edge("annotate_trajectory", "persist")
    g.add_edge("persist", END)
    return g.compile()
