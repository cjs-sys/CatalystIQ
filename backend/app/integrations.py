"""HTTP clients for Tavily, Firecrawl, Gemini vision, Gemini embeddings, OpenRouter chat."""

from __future__ import annotations

import asyncio
import json
import logging
import random
from typing import Any

import httpx

_LOG = logging.getLogger(__name__)


def _gemini_headers(api_key: str) -> dict[str, str]:
    return {
        "x-goog-api-key": api_key,
        "Content-Type": "application/json",
    }


def _gemini_error_message(status: int, body: dict[str, Any] | None) -> str:
    if not body:
        return f"HTTP {status}"
    err = body.get("error")
    if isinstance(err, dict):
        msg = err.get("message")
        code = err.get("code")
        status_name = err.get("status")
        parts = [str(p) for p in (code, status_name, msg) if p]
        if parts:
            return " | ".join(parts)
    return str(body)[:500]


async def tavily_search(http: httpx.AsyncClient, api_key: str, query: str, max_results: int = 5) -> dict[str, Any]:
    resp = await http.post(
        "https://api.tavily.com/search",
        json={
            "api_key": api_key,
            "query": query,
            "search_depth": "advanced",
            "include_answer": False,
            "max_results": max_results,
        },
    )
    resp.raise_for_status()
    return resp.json()


async def firecrawl_scrape_markdown(http: httpx.AsyncClient, api_key: str, url: str) -> str | None:
    resp = await http.post(
        "https://api.firecrawl.dev/v1/scrape",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={"url": url, "formats": ["markdown"]},
    )
    if resp.status_code >= 400:
        return None
    data = resp.json()
    if not data.get("success"):
        return None
    payload = data.get("data") or {}
    md = payload.get("markdown")
    return md if isinstance(md, str) else None


async def gemini_describe_chart(
    http: httpx.AsyncClient,
    api_key: str,
    model: str,
    image_b64: str,
    mime_type: str,
) -> str | None:
    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    )
    body = {
        "contents": [
            {
                "parts": [
                    {
                        "text": (
                            "You are a trading chart analyst. In 6–10 concise bullet points, "
                            "describe trend, notable support/resistance, volatility clustering, "
                            "and candle structure. Avoid investment advice."
                        )
                    },
                    {"inline_data": {"mime_type": mime_type, "data": image_b64}},
                ]
            }
        ]
    }
    resp = await http.post(endpoint, json=body, headers=_gemini_headers(api_key))
    try:
        out = resp.json()
    except Exception:
        return "(Gemini error: invalid JSON response)"
    if not isinstance(out, dict):
        return "(Gemini error: unexpected response shape)"
    if resp.status_code >= 400:
        return f"(Gemini HTTP {resp.status_code}) {_gemini_error_message(resp.status_code, out)}"
    pf = out.get("promptFeedback")
    if isinstance(pf, dict) and pf.get("blockReason"):
        br = pf.get("blockReason")
        return f"(Gemini blocked request: {br})"
    cands = out.get("candidates")
    if not cands:
        if out.get("error"):
            return f"(Gemini error) {_gemini_error_message(200, out)}"
        return "(Gemini returned no candidates; often wrong model name, quota, or API key.)"
    try:
        parts = cands[0]["content"]["parts"]
        texts = [p["text"] for p in parts if "text" in p]
        return "\n".join(texts).strip() or None
    except (KeyError, IndexError, TypeError):
        return "(Gemini error: missing text in candidates; check model supports vision.)"


async def gemini_embed_text(
    http: httpx.AsyncClient,
    api_key: str,
    model: str,
    text: str,
    output_dimensionality: int,
    task_type: str = "RETRIEVAL_QUERY",
) -> list[float] | None:
    """Calls Gemini embedContent; normalizes length in database layer if needed."""
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:embedContent"
    body: dict[str, Any] = {
        "content": {"parts": [{"text": text}]},
        "taskType": task_type,
    }
    if output_dimensionality > 0:
        body["outputDimensionality"] = output_dimensionality
    resp = await http.post(endpoint, json=body, headers=_gemini_headers(api_key))
    if resp.status_code >= 400:
        body.pop("outputDimensionality", None)
        resp2 = await http.post(endpoint, json=body, headers=_gemini_headers(api_key))
        if resp2.status_code >= 400:
            try:
                detail = resp2.json()
            except Exception:
                detail = None
            raise RuntimeError(
                f"Gemini embedContent failed: HTTP {resp2.status_code} "
                f"{_gemini_error_message(resp2.status_code, detail if isinstance(detail, dict) else None)}"
            ) from None
        resp = resp2
    out = resp.json()
    if isinstance(out, dict) and out.get("error"):
        raise RuntimeError(
            f"Gemini embedContent error: {_gemini_error_message(200, out)}"
        )
    emb = out.get("embedding")
    if isinstance(emb, dict) and "values" in emb:
        vals = emb["values"]
    elif isinstance(emb, list):
        vals = emb
    else:
        return None
    if not all(isinstance(x, (int, float)) for x in vals):
        return None
    return [float(x) for x in vals]


_CHAT_OVERHEAD_TOKENS = 64


def openrouter_chat_url(api_base: str) -> str:
    """Build chat/completions URL from OPENROUTER_API_BASE (e.g. https://openrouter.ai/api/v1)."""
    return f"{api_base.rstrip('/')}/chat/completions"


def _openai_style_error_message(resp: httpx.Response) -> str:
    """Short user/log-safe error from OpenAI-compatible chat/completions JSON."""
    try:
        body = resp.json()
    except Exception:
        raw = (resp.text or "")[:500]
        return f"HTTP {resp.status_code}" + (f": {raw}" if raw.strip() else "")
    if not isinstance(body, dict):
        return f"HTTP {resp.status_code}"
    err = body.get("error")
    if isinstance(err, dict):
        msg = err.get("message")
        typ = err.get("type")
        parts = [str(p) for p in (typ, msg) if p]
        if parts:
            return f"HTTP {resp.status_code}: " + " | ".join(parts)
    msg = body.get("message")
    if msg:
        return f"HTTP {resp.status_code}: {msg}"
    return f"HTTP {resp.status_code}"


def _openrouter_request_headers(
    api_key: str,
    *,
    http_referer: str = "",
    app_name: str = "",
) -> dict[str, str]:
    h: dict[str, str] = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if http_referer.strip():
        h["HTTP-Referer"] = http_referer.strip()
    if app_name.strip():
        h["X-Title"] = app_name.strip()
    return h


async def openrouter_chat_completions(
    http: httpx.AsyncClient,
    api_key: str,
    chat_url: str,
    payload: dict[str, Any],
    *,
    http_referer: str = "",
    app_name: str = "",
    max_retries: int = 6,
    base_delay_sec: float = 1.1,
    min_wait_on_rate_limit_sec: float = 8.0,
) -> httpx.Response:
    """
    POST OpenRouter chat/completions (OpenAI-compatible); on 429 / 503 retry with backoff.

    Without Retry-After, waits are floored at min_wait_on_rate_limit_sec.
    """
    headers = _openrouter_request_headers(api_key, http_referer=http_referer, app_name=app_name)
    delay = max(0.05, base_delay_sec)
    last: httpx.Response | None = None
    for attempt in range(max(1, max_retries)):
        last = await http.post(chat_url, headers=headers, json=payload)
        if last.status_code == 200:
            return last
        if last.status_code in (429, 503) and attempt < max_retries - 1:
            ra = last.headers.get("Retry-After") or last.headers.get("retry-after")
            ra_sec: float | None
            try:
                ra_sec = float(ra) if ra is not None and str(ra).strip() else None
            except (TypeError, ValueError):
                ra_sec = None
            if ra_sec is not None:
                wait = max(ra_sec, min_wait_on_rate_limit_sec * 0.25)
            else:
                wait = max(delay, min_wait_on_rate_limit_sec)
            wait = min(wait + random.uniform(0, 0.25), 120.0)
            _LOG.warning(
                "OpenRouter HTTP %s (attempt %s/%s): %s; sleeping %.1fs before retry",
                last.status_code,
                attempt + 1,
                max_retries,
                _openai_style_error_message(last),
                wait,
            )
            await asyncio.sleep(wait)
            delay = min(delay * 1.85, 90.0)
            continue
        if last.status_code >= 400:
            _LOG.warning(
                "OpenRouter chat/completions failed HTTP %s: %s",
                last.status_code,
                _openai_style_error_message(last),
            )
        return last
    assert last is not None
    return last


def approx_prompt_tokens(system_prompt: str, user_prompt: str, *, buffer_tokens: int = 0) -> int:
    """Rough token count for budgeting (~4 chars/token prose; extra overhead for role metadata)."""

    def _tok(s: str) -> int:
        return ((len(s) + 3) // 4) if s else 0

    return (
        buffer_tokens + _CHAT_OVERHEAD_TOKENS + _tok(system_prompt) + _tok(user_prompt)
    )


def squeeze_for_chat_budget(
    system_prompt: str,
    user_prompt: str,
    *,
    total_token_budget: int,
    buffer_tokens: int,
    min_completion_tokens: int,
    completion_ceiling: int,
) -> tuple[str, str, int]:
    """
    Return (system, user_shrunk, max_tokens) so approximate (input_tokens + max_tokens) fits budget.

    When the tier caps total context near 12k tokens, shrink the user blob before the request.
    """

    def _room(us: str) -> int:
        return total_token_budget - approx_prompt_tokens(system_prompt, us, buffer_tokens=buffer_tokens)

    u = user_prompt
    while _room(u) < min_completion_tokens and len(u) > 880:
        u = truncate(u, max(800, int(len(u) * 0.82)))

    room = max(0, _room(u))
    mx = min(completion_ceiling, max(96, room - 40))
    mx = min(mx, room - 8)
    return system_prompt, u, mx


def _assistant_text_from_chat_response(out: dict[str, Any]) -> tuple[str | None, str | None]:
    """
    Extract assistant text from an OpenAI-compatible chat/completions JSON body.

    OpenRouter / Gemini / others may use string content, null, list parts with varying
    `type`, or put prose in `reasoning` / `reasoning_content`. Returns (text, err_detail).
    """
    err = out.get("error")
    if isinstance(err, dict):
        em = err.get("message")
        if em:
            return None, str(em)[:800]
        return None, str(err)[:800]

    choices = out.get("choices")
    if not isinstance(choices, list) or len(choices) == 0:
        return None, "response has no choices[] (empty completion)"

    ch0: Any = choices[0]
    if not isinstance(ch0, dict):
        return None, "choices[0] is not an object"

    # Legacy completions shape
    if isinstance(ch0.get("text"), str) and ch0["text"].strip():
        return ch0["text"].strip(), None

    msg = ch0.get("message")
    if isinstance(msg, str) and msg.strip():
        return msg.strip(), None
    if not isinstance(msg, dict):
        delta = ch0.get("delta")
        if isinstance(delta, dict):
            dc = delta.get("content")
            if isinstance(dc, str) and dc.strip():
                return dc.strip(), None
        # Some proxies expose content on the choice
        alt = ch0.get("content")
        if isinstance(alt, str) and alt.strip():
            return alt.strip(), None
        return None, f"choices[0] keys: {sorted(ch0.keys())!s}"[:500]

    refusal = msg.get("refusal")
    if isinstance(refusal, str) and refusal.strip():
        return None, f"model refusal: {refusal.strip()[:600]}"

    def _from_reasoning(m: dict[str, Any]) -> str | None:
        for key in ("reasoning", "reasoning_content", "reasoning_text"):
            v = m.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
        return None

    def _text_from_content_parts(parts: list[Any]) -> str:
        buf: list[str] = []

        def walk(p: Any) -> None:
            if isinstance(p, str) and p:
                buf.append(p)
            elif isinstance(p, dict):
                nested = p.get("parts")
                if isinstance(nested, list):
                    for x in nested:
                        walk(x)
                t = p.get("text")
                if isinstance(t, str) and t:
                    buf.append(t)
                v = p.get("value")
                if isinstance(v, str) and v:
                    buf.append(v)
                c = p.get("content")
                if isinstance(c, str) and c:
                    buf.append(c)
                elif isinstance(c, list):
                    for x in c:
                        walk(x)

        for part in parts:
            walk(part)
        return "".join(buf).strip()

    c = msg.get("content")
    parts_fb = msg.get("parts")
    if (
        isinstance(parts_fb, list)
        and len(parts_fb) > 0
        and (c is None or c == [] or (isinstance(c, str) and not c.strip()))
    ):
        c = parts_fb

    if isinstance(c, str):
        t = c.strip()
        if t:
            return t, None
        r = _from_reasoning(msg)
        if r:
            return r, None
        return None, "message.content is empty string"
    if isinstance(c, dict):
        t = c.get("text")
        if isinstance(t, str) and t.strip():
            return t.strip(), None
        inner = c.get("content")
        if isinstance(inner, str) and inner.strip():
            return inner.strip(), None
        r = _from_reasoning(msg)
        if r:
            return r, None
        return None, f"message.content is object without usable text; keys={sorted(c.keys())!s}"[:500]
    if isinstance(c, list):
        merged = _text_from_content_parts(c)
        if merged:
            return merged, None
        r = _from_reasoning(msg)
        if r:
            return r, None
        fr = ch0.get("finish_reason")
        return None, (
            f"message.content is a list but no text extracted (len={len(c)}, "
            f"finish_reason={fr!r})"
        )
    if c is None:
        r = _from_reasoning(msg)
        if r:
            return r, None
        tc = msg.get("tool_calls")
        if isinstance(tc, list) and tc:
            return None, "model returned tool_calls instead of text (unexpected for this client)"
        return None, f"message.content is null; message keys: {sorted(msg.keys())!s}"[:500]

    return None, f"message.content has unexpected type {type(c).__name__}"


async def openrouter_chat_json(
    http: httpx.AsyncClient,
    api_key: str,
    chat_url: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    *,
    http_referer: str = "",
    app_name: str = "",
    total_token_budget: int = 12000,
    buffer_tokens: int = 128,
    completion_ceiling: int = 1536,
    min_completion_tokens: int = 448,
    max_rate_limit_retries: int = 6,
    retry_base_delay_sec: float = 1.1,
    min_rate_limit_wait_sec: float = 8.0,
) -> dict[str, Any] | None:
    sp, up, mx = squeeze_for_chat_budget(
        system_prompt,
        user_prompt,
        total_token_budget=total_token_budget,
        buffer_tokens=buffer_tokens,
        min_completion_tokens=min_completion_tokens,
        completion_ceiling=completion_ceiling,
    )
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": sp},
            {"role": "user", "content": up},
        ],
        "temperature": 0.2,
        "max_tokens": mx,
        "response_format": {"type": "json_object"},
    }
    resp = await openrouter_chat_completions(
        http,
        api_key,
        chat_url,
        payload,
        http_referer=http_referer,
        app_name=app_name,
        max_retries=max_rate_limit_retries,
        base_delay_sec=retry_base_delay_sec,
        min_wait_on_rate_limit_sec=min_rate_limit_wait_sec,
    )
    if resp.status_code >= 400:
        del payload["response_format"]
        resp = await openrouter_chat_completions(
            http,
            api_key,
            chat_url,
            payload,
            http_referer=http_referer,
            app_name=app_name,
            max_retries=max_rate_limit_retries,
            base_delay_sec=retry_base_delay_sec,
            min_wait_on_rate_limit_sec=min_rate_limit_wait_sec,
        )
    if resp.status_code >= 400:
        return None
    out = resp.json()
    if not isinstance(out, dict):
        return None
    raw, extract_err = _assistant_text_from_chat_response(out)
    if not raw:
        _LOG.warning(
            "OpenRouter JSON completion: no assistant text (%s); model=%s",
            extract_err,
            model,
        )
        return None
    try:
        return json.loads(raw)
    except Exception:
        pass
    if "```" in raw:
        start = raw.find("{")
        end = raw.rfind("}") + 1
        if start >= 0 and end > start:
            try:
                return json.loads(raw[start:end])
            except Exception:
                return None
    return None


async def openrouter_chat(
    http: httpx.AsyncClient,
    api_key: str,
    chat_url: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    *,
    http_referer: str = "",
    app_name: str = "",
    total_token_budget: int = 12000,
    buffer_tokens: int = 128,
    completion_ceiling: int = 2048,
    min_completion_tokens: int = 512,
    max_rate_limit_retries: int = 6,
    retry_base_delay_sec: float = 1.1,
    min_rate_limit_wait_sec: float = 8.0,
) -> tuple[str | None, str | None]:
    sp, up, mx = squeeze_for_chat_budget(
        system_prompt,
        user_prompt,
        total_token_budget=total_token_budget,
        buffer_tokens=buffer_tokens,
        min_completion_tokens=min_completion_tokens,
        completion_ceiling=completion_ceiling,
    )
    resp = await openrouter_chat_completions(
        http,
        api_key,
        chat_url,
        {
            "model": model,
            "messages": [
                {"role": "system", "content": sp},
                {"role": "user", "content": up},
            ],
            "temperature": 0.3,
            "max_tokens": mx,
        },
        http_referer=http_referer,
        app_name=app_name,
        max_retries=max_rate_limit_retries,
        base_delay_sec=retry_base_delay_sec,
        min_wait_on_rate_limit_sec=min_rate_limit_wait_sec,
    )
    if resp.status_code >= 400:
        return None, _openai_style_error_message(resp)
    out = resp.json()
    if not isinstance(out, dict):
        return None, f"HTTP {resp.status_code}: invalid JSON from OpenRouter"
    text, detail = _assistant_text_from_chat_response(out)
    if text:
        return text, None
    return None, f"HTTP {resp.status_code}: {detail or 'unexpected response shape from OpenRouter'}"


def truncate(s: str, max_chars: int) -> str:
    s = s.strip()
    return s if len(s) <= max_chars else s[: max_chars - 3] + "..."
