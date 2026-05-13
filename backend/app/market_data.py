"""Daily OHLC from Yahoo Finance chart API (no key) + optional Finnhub company profile (profile2).

Finnhub free plans block ``/stock/candle`` (403). Profile2 works on typical free keys.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx

FINNHUB_BASE = "https://finnhub.io/api/v1"

_YAHOO_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}

# Max bars to retain per **user-facing** Yahoo range (trading sessions; ~252 per year US equities).
_ROW_CAP_BY_YAHOO_RANGE: dict[str, int] = {
    "6mo": 140,
    "1y": 270,
    "2y": 530,
    "5y": 1320,
}

# Yahoo ``range`` param occasionally under-delivers (e.g. ``5y`` ≈ ~4 trading years). Map UI choice → API.
_YAHOO_API_RANGE_BY_UI: dict[str, str] = {
    "6mo": "6mo",
    "1y": "1y",
    # Ask for extra history where we truncate with ``_ROW_CAP``.
    "2y": "5y",
    "5y": "10y",
}


def _redact_secrets(msg: str, token: str) -> str:
    if token and len(token) > 6 and token in msg:
        return msg.replace(token, "***")
    return msg


async def finnhub_get(
    http: httpx.AsyncClient,
    token: str,
    path: str,
    params: dict[str, str | int],
) -> dict[str, Any]:
    q = {**params, "token": token}
    resp = await http.get(f"{FINNHUB_BASE}/{path}", params=q)
    resp.raise_for_status()
    return resp.json()


def _format_market_cap_millions(mc: Any) -> str | None:
    if mc is None:
        return None
    try:
        v = float(mc) * 1e6
    except (TypeError, ValueError):
        return str(mc)
    if v >= 1e12:
        return f"${v / 1e12:.2f}T"
    if v >= 1e9:
        return f"${v / 1e9:.2f}B"
    if v >= 1e6:
        return f"${v / 1e6:.2f}M"
    return f"${v:,.0f}"


def parse_finnhub_profile(data: dict[str, Any], ticker: str) -> dict[str, Any] | None:
    if not isinstance(data, dict) or not (data.get("ticker") or data.get("name")):
        return None
    industry = data.get("finnhubIndustry") or ""
    desc_parts = [
        data.get("name"),
        data.get("country"),
        data.get("exchange"),
        data.get("weburl"),
    ]
    description = " · ".join(p for p in desc_parts if p).strip()
    if len(description) > 650:
        description = description[:647] + "..."
    logo = data.get("logo")
    logo_url = str(logo).strip() if logo else None
    return {
        "symbol": data.get("ticker") or ticker,
        "name": data.get("name"),
        "logo": logo_url if logo_url and logo_url.startswith("http") else None,
        "sector": industry or data.get("exchange") or None,
        "industry": industry or None,
        "market_cap": _format_market_cap_millions(data.get("marketCapitalization")),
        "pe_ratio": None,
        "dividend_yield": None,
        "description": description or None,
    }


async def fetch_yahoo_daily_series(
    http: httpx.AsyncClient,
    ticker: str,
    yahoo_range: str = "2y",
) -> tuple[list[dict[str, Any]], str | None]:
    """Yahoo ``v8/finance/chart`` daily bars (unofficial; no API key)."""
    allowed = {"6mo", "1y", "2y", "5y"}
    rng = yahoo_range if yahoo_range in allowed else "2y"
    yahoo_api_range = _YAHOO_API_RANGE_BY_UI.get(rng, rng)
    sym = ticker.strip().upper()
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}"
    params = {"interval": "1d", "range": yahoo_api_range}
    try:
        resp = await http.get(url, params=params, headers=_YAHOO_HEADERS)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        return [], f"Yahoo chart request failed: {exc}"[:300]

    chart = data.get("chart", {})
    err = chart.get("error")
    if err:
        desc = err.get("description") if isinstance(err, dict) else str(err)
        return [], (desc or "Yahoo chart error")[:300]

    results = chart.get("result")
    if not isinstance(results, list) or not results:
        return [], "Yahoo returned no chart data for this symbol."

    r0 = results[0]
    ts = r0.get("timestamp") or []
    quotes = (r0.get("indicators") or {}).get("quote") or []
    q0 = quotes[0] if quotes else {}
    o = q0.get("open") or []
    h = q0.get("high") or []
    low = q0.get("low") or []
    c = q0.get("close") or []
    v = q0.get("volume") or []
    n = min(len(ts), len(o), len(h), len(low), len(c), len(v))
    rows: list[dict[str, Any]] = []
    for i in range(n):
        try:
            if c[i] is None:
                continue
            tsec = int(ts[i])
            date_str = datetime.fromtimestamp(tsec, UTC).strftime("%Y-%m-%d")
            rows.append(
                {
                    "date": date_str,
                    "open": float(o[i]) if o[i] is not None else float(c[i]),
                    "high": float(h[i]) if h[i] is not None else float(c[i]),
                    "low": float(low[i]) if low[i] is not None else float(c[i]),
                    "close": float(c[i]),
                    "volume": float(v[i]) if v[i] is not None else 0.0,
                }
            )
        except (TypeError, ValueError, IndexError, OSError):
            continue
    rows.sort(key=lambda r: r["date"])
    cap = _ROW_CAP_BY_YAHOO_RANGE.get(rng, 530)
    return rows[-cap:], None


def summarize_series_for_vision(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "No daily price series available."
    last = rows[-1]
    first = rows[0]
    n = len(rows)
    closes = [float(r["close"]) for r in rows if r.get("close") is not None]
    if len(closes) < 2:
        return f"Single print: {last.get('date')} close {last.get('close')}."
    ret_window = (closes[-1] / closes[0] - 1.0) * 100.0
    last5 = closes[-5:]
    vol5 = sum(abs(last5[i] / last5[i - 1] - 1) for i in range(1, len(last5))) / max(len(last5) - 1, 1) * 100
    hi = max(rows, key=lambda r: float(r["close"]))
    lo = min(rows, key=lambda r: float(r["close"]))
    return (
        f"Daily tape summary ({n} sessions, {first['date']} → {last['date']}): "
        f"window return ~{ret_window:.2f}%; recent ~5d avg |daily move| ~{vol5:.2f}%; "
        f"period high close {hi['close']} on {hi['date']}; period low close {lo['close']} on {lo['date']}."
    )


def rows_with_daily_return(rows: list[dict[str, Any]], max_rows: int = 70) -> list[dict[str, Any]]:
    """Last ``max_rows`` sessions with day-over-day close %, volume, and optional tape detail.

    When OHLC fields exist on each row (Yahoo / client series), adds:
    ``intraday_range_pct`` (high-low as % of close), ``gap_vs_prev_close_pct`` (open vs prior close),
    ``volume_vs_prior_pct`` (volume change vs prior day).
    """
    out: list[dict[str, Any]] = []
    prev_c: float | None = None
    prev_vol: float = 0.0
    for r in rows[-max_rows:]:
        c = float(r["close"])
        pct = 0.0 if prev_c is None or prev_c == 0 else (c / prev_c - 1.0) * 100.0
        vol = int(r.get("volume") or 0)
        row: dict[str, Any] = {
            "date": r["date"],
            "close": round(c, 4),
            "daily_return_pct": round(pct, 3),
            "volume": vol,
        }
        if prev_c is not None and prev_c != 0:
            try:
                o = float(r.get("open", c))
                row["gap_vs_prev_close_pct"] = round((o / prev_c - 1.0) * 100.0, 3)
            except (TypeError, ValueError):
                pass
            try:
                hi = float(r.get("high", c))
                lo = float(r.get("low", c))
                if c != 0:
                    row["intraday_range_pct"] = round((hi - lo) / c * 100.0, 3)
            except (TypeError, ValueError):
                pass
            if prev_vol > 0:
                row["volume_vs_prior_pct"] = round((vol / prev_vol - 1.0) * 100.0, 1)
        out.append(row)
        prev_c = c
        prev_vol = float(vol)
    return out


async def fetch_market_snapshot(
    http: httpx.AsyncClient,
    finnhub_token: str,
    ticker: str,
    yahoo_range: str = "2y",
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, str | None]:
    """
    Returns (daily_series, company_profile, error_message).

    - Daily OHLC: **Yahoo Finance** ``v8/finance/chart`` (no API key; subject to Yahoo availability).
    - Company profile: **Finnhub** ``profile2`` when ``FINNHUB_API_KEY`` is set (optional).
    """
    series, y_err = await fetch_yahoo_daily_series(http, ticker, yahoo_range=yahoo_range)
    if y_err:
        return [], None, y_err

    profile: dict[str, Any] | None = None
    if finnhub_token.strip():
        try:
            profile_raw = await finnhub_get(
                http,
                finnhub_token,
                "stock/profile2",
                {"symbol": ticker.strip().upper()},
            )
            profile = parse_finnhub_profile(profile_raw, ticker) if isinstance(profile_raw, dict) else None
        except Exception as exc:
            _ = _redact_secrets(str(exc), finnhub_token)

    return series, profile, None
