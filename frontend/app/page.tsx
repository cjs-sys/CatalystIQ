"use client";

import {
  Suspense,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  ColorType,
  CrosshairMode,
  createChart,
  isBusinessDay,
  isUTCTimestamp,
} from "lightweight-charts";
import type { AreaData, SeriesMarker, Time } from "lightweight-charts";
import ReactMarkdown from "react-markdown";
import { FadeIn, Stagger, StaggerItem } from "@/components/motion/fades";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { PillToggleGroup } from "@/components/ui/pill-toggle-group";
import { SectionLabel } from "@/components/ui/section-label";

const API_URL =
  process.env.NEXT_PUBLIC_API_URL?.replace(/\/$/, "") || "http://127.0.0.1:7860";

const CHART_BG = "#0c0c0f";
const CHART_GRID = "#1f1f24";
const CHART_TEXT = "#a1a1aa";
const CHART_LINE = "#34d399";
/** Ignore float/jitter when deciding if any sessions are off-screen (zoomed in). */
const CHART_ZOOMED_BARS_EPS = 0.55;
const LS_TICKER_KEY = "ce_ticker";
const LS_WATCHLIST_KEY = "ce_watchlist";
const LS_CHART_RANGE_KEY = "ce_chart_range";
const LS_BRIEFING_TEMPLATE_KEY = "ce_briefing_template";
const MAX_CHART_IMAGE_BYTES = 5 * 1024 * 1024;
const PROFILE_DESC_COLLAPSE_AT = 220;
const TICKER_PATTERN = /^[A-Z0-9.-]{1,12}$/i;

type YahooRange = "6mo" | "1y" | "2y" | "5y";
type BriefingTemplate = "default" | "earnings" | "macro" | "technical";

type HealthPayload = {
  status?: string;
  agent_enabled?: boolean;
  agent_ready?: boolean;
  database_pool?: boolean;
  keys_configured?: Record<string, boolean>;
};

function explainMemoryPersist(code: string | null | undefined): string | null {
  if (!code) return null;
  switch (code) {
    case "saved":
      return "Briefing stored in Postgres (market_memory) for similarity search on future runs.";
    case "skipped_no_database":
      return "Briefing was not saved: no DB pool active. Set DATABASE_URL and restart — check GET /health for database_pool.";
    case "skipped_no_embeddings_key":
      return "Briefing was not saved: GOOGLE_API_KEY is needed to embed text before insert.";
    case "skipped_empty_briefing":
      return "Briefing was not saved: output text was empty.";
    case "failed":
      return "Briefing could not be written to market_memory. Server returns a redacted reason below if available.";
    default:
      return `Briefing persistence: ${code}`;
  }
}

type OhlcRow = {
  date: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
};

type CompanyProfile = {
  symbol?: string;
  name?: string;
  logo?: string | null;
  sector?: string;
  industry?: string;
  market_cap?: string;
  pe_ratio?: string;
  description?: string;
};

type HoverPoint = { date: string; reason: string };
type SignificantSession = { date: string; daily_return_pct?: number; close?: number };

function loadWatchlistFromStorage(): string[] {
  if (typeof window === "undefined") return [];
  try {
    const raw = localStorage.getItem(LS_WATCHLIST_KEY);
    if (!raw) return [];
    const j = JSON.parse(raw) as unknown;
    if (!Array.isArray(j)) return [];
    const out: string[] = [];
    for (const x of j) {
      const s = String(x).trim().toUpperCase();
      if (TICKER_PATTERN.test(s) && !out.includes(s)) out.push(s);
    }
    return out.slice(0, 20);
  } catch {
    return [];
  }
}

function readStoredRange(): YahooRange {
  if (typeof window === "undefined") return "2y";
  try {
    const s = localStorage.getItem(LS_CHART_RANGE_KEY);
    if (s === "6mo" || s === "1y" || s === "2y" || s === "5y") return s;
  } catch {
    /* */
  }
  return "2y";
}

function readStoredTemplate(): BriefingTemplate {
  if (typeof window === "undefined") return "default";
  try {
    const s = localStorage.getItem(LS_BRIEFING_TEMPLATE_KEY);
    if (s === "default" || s === "earnings" || s === "macro" || s === "technical") return s;
  } catch {
    /* */
  }
  return "default";
}

function timeToDateStr(time: Time | undefined): string | null {
  if (time == null) return null;
  if (typeof time === "string") return time.slice(0, 10);
  if (isUTCTimestamp(time)) {
    let sec = time as number;
    if (!Number.isFinite(sec)) return null;
    // Library uses seconds; guard mistaken ms values.
    if (sec > 1e12) sec /= 1000;
    const d = new Date(sec * 1000);
    if (Number.isNaN(d.getTime())) return null;
    const y = d.getUTCFullYear();
    const mo = String(d.getUTCMonth() + 1).padStart(2, "0");
    const day = String(d.getUTCDate()).padStart(2, "0");
    return `${y}-${mo}-${day}`;
  }
  if (isBusinessDay(time)) {
    const t = time;
    const mo = String(t.month).padStart(2, "0");
    const d = String(t.day).padStart(2, "0");
    return `${t.year}-${mo}-${d}`;
  }
  return null;
}

function usePrefersReducedMotion(): boolean {
  const [reduced, setReduced] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    setReduced(mq.matches);
    const on = () => setReduced(mq.matches);
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  return reduced;
}

function formatUsd(n: number): string {
  return n.toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

function classifyMarketFailure(err: unknown, res: Response | null): string {
  if (err instanceof DOMException && err.name === "AbortError") {
    return "";
  }
  if (err instanceof TypeError) {
    return "Network error — check your connection and that the API is reachable.";
  }
  if (res) {
    if (res.status === 400) {
      return "Invalid ticker format. Use letters, numbers, dots, or hyphens (max 12 characters).";
    }
    if (res.status === 404) {
      return "Market endpoint not found. Confirm the backend URL (NEXT_PUBLIC_API_URL).";
    }
    if (res.status >= 500) {
      return "The market service returned a server error. Try again in a moment.";
    }
  }
  if (err instanceof Error) return err.message;
  return "Market load failed.";
}

function PageFallback() {
  return (
    <div className="app-backdrop relative min-h-screen text-zinc-100">
      <div className="pointer-events-none fixed inset-0 ce-grid-mask opacity-70" aria-hidden />
      <header className="sticky top-0 z-40 border-b border-[var(--border)] bg-[var(--background)]/82 backdrop-blur-2xl">
        <div className="mx-auto flex h-[3.65rem] max-w-7xl animate-pulse items-center px-4 sm:px-8">
          <div className="h-10 w-40 rounded-xl bg-zinc-800/50" />
        </div>
        <div className="ce-header-rule mx-auto max-w-7xl" />
      </header>
      <main className="mx-auto max-w-7xl px-4 py-12 sm:px-8">
        <div className="mb-10 space-y-3">
          <div className="h-14 max-w-xl animate-pulse rounded-2xl bg-zinc-800/35" />
          <div className="h-5 max-w-lg animate-pulse rounded-lg bg-zinc-800/25" />
        </div>
        <div className="grid animate-pulse gap-6 lg:grid-cols-12">
          <div className="h-96 rounded-3xl bg-zinc-900/35 lg:col-span-5" />
          <div className="h-[28rem] rounded-3xl bg-zinc-900/25 lg:col-span-7" />
        </div>
      </main>
    </div>
  );
}

function HomeInner() {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const urlSymbol = useMemo(
    () => (searchParams.get("symbol") ?? "").trim().toUpperCase(),
    [searchParams],
  );

  const [ticker, setTicker] = useState("");
  const [pct, setPct] = useState("1.6");
  const [file, setFile] = useState<File | null>(null);
  const [filePreviewUrl, setFilePreviewUrl] = useState<string | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadingMarket, setLoadingMarket] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [briefing, setBriefing] = useState<string | null>(null);
  const [copyDone, setCopyDone] = useState(false);
  const [series, setSeries] = useState<OhlcRow[]>([]);
  const [profile, setProfile] = useState<CompanyProfile | null>(null);
  const [logoFailed, setLogoFailed] = useState(false);
  const [marketError, setMarketError] = useState<string | null>(null);
  const [hoverPoints, setHoverPoints] = useState<HoverPoint[]>([]);
  const [significantSessions, setSignificantSessions] = useState<SignificantSession[]>([]);
  const [crosshairReason, setCrosshairReason] = useState<string | null>(null);
  const [profileDescExpanded, setProfileDescExpanded] = useState(false);
  const [apiLocalWarning, setApiLocalWarning] = useState(false);
  const [watchlist, setWatchlist] = useState<string[]>(() => loadWatchlistFromStorage());
  const [chartRange, setChartRange] = useState<YahooRange>(() => readStoredRange());
  const [briefingTemplate, setBriefingTemplate] = useState<BriefingTemplate>(() =>
    readStoredTemplate(),
  );
  const [researchUrls, setResearchUrls] = useState<string[]>([]);
  const [health, setHealth] = useState<HealthPayload | null>(null);
  const [memoryPersistCode, setMemoryPersistCode] = useState<string | null>(null);
  const [memoryPersistDetail, setMemoryPersistDetail] = useState<string | null>(null);

  const chartWrapRef = useRef<HTMLDivElement>(null);
  const hoverMapRef = useRef<Record<string, string>>({});
  const lastMarketFetchRef = useRef<{ sym: string; range: YahooRange } | null>(null);
  const marketAbortRef = useRef<AbortController | null>(null);
  const agentAbortRef = useRef<AbortController | null>(null);
  const lsHydratedRef = useRef(false);
  const reduceMotion = usePrefersReducedMotion();

  const apiDisplay = useMemo(() => {
    try {
      const u = new URL(API_URL);
      return u.host + (u.pathname !== "/" ? u.pathname : "");
    } catch {
      return API_URL.replace(/^https?:\/\//, "");
    }
  }, []);

  const profileInitial = useMemo(() => {
    const n = profile?.name?.trim();
    if (n) return n.charAt(0).toUpperCase();
    const s = profile?.symbol?.trim();
    if (s) return s.charAt(0).toUpperCase();
    return "?";
  }, [profile]);

  const lastCloseStats = useMemo(() => {
    if (series.length < 1) return null;
    const last = series[series.length - 1]!;
    const prev = series.length >= 2 ? series[series.length - 2]! : null;
    const close = last.close;
    if (prev == null) {
      return { close, changePct: null as number | null, date: last.date };
    }
    const changePct = ((close - prev.close) / prev.close) * 100;
    return { close, changePct, date: last.date };
  }, [series]);

  const chartSymbol = useMemo(() => ticker.trim().toUpperCase() || "—", [ticker]);

  const chartDateSpan = useMemo(() => {
    if (series.length < 2) return null;
    const a = series[0]!.date.slice(0, 10);
    const b = series[series.length - 1]!.date.slice(0, 10);
    return { from: a, to: b };
  }, [series]);

  useEffect(() => {
    try {
      localStorage.setItem(LS_CHART_RANGE_KEY, chartRange);
    } catch {
      /* */
    }
  }, [chartRange]);

  useEffect(() => {
    try {
      localStorage.setItem(LS_BRIEFING_TEMPLATE_KEY, briefingTemplate);
    } catch {
      /* */
    }
  }, [briefingTemplate]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const r = await fetch(`${API_URL}/health`);
        const j = (await r.json()) as HealthPayload;
        if (!cancelled) setHealth(j);
      } catch {
        if (!cancelled) setHealth({ status: "unreachable" });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const host = window.location.hostname;
    const isLocalPage = host === "localhost" || host === "127.0.0.1";
    const apiLocal =
      /127\.0\.0\.1|localhost/i.test(API_URL) ||
      API_URL.startsWith("http://127.") ||
      API_URL.includes("://localhost");
    setApiLocalWarning(!isLocalPage && apiLocal);
  }, []);

  /** URL `?symbol=` wins; otherwise hydrate once from localStorage. */
  useEffect(() => {
    if (urlSymbol && TICKER_PATTERN.test(urlSymbol)) {
      setTicker(urlSymbol);
      return;
    }
    if (!lsHydratedRef.current) {
      lsHydratedRef.current = true;
      try {
        const saved = localStorage.getItem(LS_TICKER_KEY);
        if (saved?.trim()) {
          setTicker((t) => (t.trim() ? t : saved.trim().toUpperCase()));
        }
      } catch {
        /* private mode */
      }
    }
  }, [urlSymbol]);

  useEffect(() => {
    const t = window.setTimeout(() => {
      const s = ticker.trim().toUpperCase();
      if (!s || !TICKER_PATTERN.test(s)) return;
      try {
        localStorage.setItem(LS_TICKER_KEY, s);
      } catch {
        /* */
      }
    }, 400);
    return () => window.clearTimeout(t);
  }, [ticker]);

  useEffect(() => {
    setLogoFailed(false);
    setProfileDescExpanded(false);
  }, [profile?.symbol, profile?.logo]);

  useEffect(() => {
    const m: Record<string, string> = {};
    for (const h of hoverPoints) m[h.date] = h.reason;
    hoverMapRef.current = m;
  }, [hoverPoints]);

  useEffect(() => {
    return () => {
      if (filePreviewUrl) URL.revokeObjectURL(filePreviewUrl);
    };
  }, [filePreviewUrl]);

  useEffect(() => {
    return () => {
      marketAbortRef.current?.abort();
      agentAbortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    const el = chartWrapRef.current;
    if (!el || series.length === 0) return;

    el.innerHTML = "";
    const chart = createChart(el, {
      layout: {
        background: { type: ColorType.Solid, color: CHART_BG },
        textColor: CHART_TEXT,
        fontFamily: "var(--font-app-sans), ui-sans-serif, system-ui, sans-serif",
      },
      width: el.clientWidth,
      height: 440,
      grid: {
        vertLines: { color: CHART_GRID },
        horzLines: { color: CHART_GRID },
      },
      crosshair: { mode: CrosshairMode.Magnet },
      rightPriceScale: { borderColor: CHART_GRID },
      handleScroll: {
        mouseWheel: true,
        pressedMouseMove: false,
        horzTouchDrag: false,
        vertTouchDrag: true,
      },
      timeScale: {
        borderColor: CHART_GRID,
        fixLeftEdge: true,
        fixRightEdge: true,
        lockVisibleTimeRangeOnResize: false,
        minBarSpacing: 0,
        rightOffset: 0,
      },
    });

    const area = chart.addAreaSeries({
      lineColor: CHART_LINE,
      topColor: "rgba(52, 211, 153, 0.35)",
      bottomColor: "rgba(52, 211, 153, 0.02)",
      lineWidth: 2,
      priceLineVisible: false,
    });

    const data: AreaData<Time>[] = series.map((r) => ({
      time: r.date.slice(0, 10) as Time,
      value: r.close,
    }));
    area.setData(data);

    const relevantDates = new Set(
      significantSessions.map((s) => s.date.slice(0, 10)).filter(Boolean),
    );

    const markers: SeriesMarker<Time>[] = [];
    for (const s of significantSessions) {
      const d = s.date.slice(0, 10);
      if (!d || !data.some((p) => String(p.time).slice(0, 10) === d)) continue;
      const dayPct = Number(s.daily_return_pct ?? 0);
      const pctLabel = Number.isFinite(dayPct) ? dayPct : 0;
      const up = pctLabel >= 0;
      markers.push({
        time: d as Time,
        position: up ? "aboveBar" : "belowBar",
        shape: up ? "arrowUp" : "arrowDown",
        color: up ? "#34d399" : "#fb7185",
        size: 1.15,
        text: `${up ? "+" : ""}${pctLabel.toFixed(1)}%`,
      });
    }
    area.setMarkers(markers);

    const ts = chart.timeScale();
    const pinXToSessionRange = () => {
      if (data.length >= 2)
        ts.setVisibleRange({
          from: data[0]!.time,
          to: data[data.length - 1]!.time,
        });
      else ts.fitContent();
    };

    const updateScrollForZoom = () => {
      requestAnimationFrame(() => {
        if (data.length < 2) {
          chart.applyOptions({
            handleScroll: {
              mouseWheel: true,
              pressedMouseMove: false,
              horzTouchDrag: false,
              vertTouchDrag: true,
            },
          });
          return;
        }
        const lr = ts.getVisibleLogicalRange();
        if (!lr) return;
        const bi = area.barsInLogicalRange(lr);
        const zoomed =
          bi != null &&
          (bi.barsBefore > CHART_ZOOMED_BARS_EPS ||
            bi.barsAfter > CHART_ZOOMED_BARS_EPS);
        chart.applyOptions({
          handleScroll: {
            mouseWheel: true,
            pressedMouseMove: zoomed,
            horzTouchDrag: zoomed,
            vertTouchDrag: true,
          },
        });
      });
    };

    pinXToSessionRange();
    updateScrollForZoom();

    ts.subscribeVisibleLogicalRangeChange(updateScrollForZoom);

    chart.subscribeCrosshairMove((param) => {
      if (!param?.time || param.point === undefined) {
        setCrosshairReason(null);
        return;
      }
      if (param.point.x < 0 || param.point.y < 0) {
        setCrosshairReason(null);
        return;
      }
      const d = timeToDateStr(param.time);
      if (!d) {
        setCrosshairReason(null);
        return;
      }
      if (relevantDates.size === 0) {
        setCrosshairReason(null);
        return;
      }
      if (!relevantDates.has(d)) {
        setCrosshairReason(null);
        return;
      }
      const reason = hoverMapRef.current[d];
      if (!reason?.trim()) {
        setCrosshairReason(null);
        return;
      }
      setCrosshairReason(reason);
    });

    const ro = new ResizeObserver(() => {
      if (!chartWrapRef.current) return;
      chart.applyOptions({ width: chartWrapRef.current.clientWidth });
      requestAnimationFrame(() => {
        pinXToSessionRange();
        updateScrollForZoom();
      });
    });
    ro.observe(el);

    return () => {
      ts.unsubscribeVisibleLogicalRangeChange(updateScrollForZoom);
      ro.disconnect();
      chart.remove();
    };
  }, [series, significantSessions]);

  const syncUrlSymbol = useCallback(
    (sym: string) => {
      const next = new URLSearchParams(searchParams.toString());
      next.set("symbol", sym);
      router.replace(`${pathname}?${next.toString()}`, { scroll: false });
    },
    [pathname, router, searchParams],
  );

  const addToWatchlist = useCallback(() => {
    const s = ticker.trim().toUpperCase();
    if (!TICKER_PATTERN.test(s)) return;
    setWatchlist((prev) => {
      if (prev.includes(s)) return prev;
      const next = [...prev, s].slice(0, 20);
      try {
        localStorage.setItem(LS_WATCHLIST_KEY, JSON.stringify(next));
      } catch {
        /* */
      }
      return next;
    });
  }, [ticker]);

  const removeFromWatchlist = useCallback((sym: string) => {
    setWatchlist((prev) => {
      const next = prev.filter((x) => x !== sym);
      try {
        localStorage.setItem(LS_WATCHLIST_KEY, JSON.stringify(next));
      } catch {
        /* */
      }
      return next;
    });
  }, []);

  const loadMarket = useCallback(async () => {
    setError(null);
    setMarketError(null);
    setBriefing(null);
    setResearchUrls([]);
    setMemoryPersistCode(null);
    setMemoryPersistDetail(null);
    setHoverPoints([]);
    setSignificantSessions([]);
    setCrosshairReason(null);
    const sym = ticker.trim().toUpperCase();
    if (sym === "") {
      return;
    }
    if (!TICKER_PATTERN.test(sym)) {
      setError(
        "Ticker format looks invalid. Use up to 12 characters: letters, numbers, dots, or hyphens.",
      );
      return;
    }

    marketAbortRef.current?.abort();
    marketAbortRef.current = new AbortController();
    const { signal } = marketAbortRef.current;

    setLoadingMarket(true);
    let res: Response | null = null;
    try {
      res = await fetch(
        `${API_URL}/market/${encodeURIComponent(sym)}?${new URLSearchParams({ range: chartRange })}`,
        {
          signal,
        },
      );
      const raw = await res.text();
      let data: {
        ticker?: string;
        series?: OhlcRow[];
        company_profile?: CompanyProfile | null;
        error?: string | null;
      };
      try {
        data = JSON.parse(raw) as typeof data;
      } catch {
        throw new Error(
          res.ok
            ? "Unexpected response from the market API (not JSON)."
            : raw || res.statusText,
        );
      }
      if (!res.ok) {
        const detail = (data as { detail?: string }).detail;
        throw new Error(
          typeof detail === "string" ? detail : raw || `HTTP ${res.status}`,
        );
      }
      const rows = data.series || [];
      setSeries(rows);
      setProfile(data.company_profile ?? null);
      if (data.error) setMarketError(data.error);
      else setMarketError(null);

      if (rows.length === 0) {
        setError(
          "The API responded OK but returned no price rows. The symbol may be unavailable on the data source.",
        );
      } else {
        setError(null);
        syncUrlSymbol(sym);
        lastMarketFetchRef.current = { sym, range: chartRange };
      }
    } catch (e) {
      const msg = classifyMarketFailure(e, res);
      if (msg) setError(msg);
    } finally {
      setLoadingMarket(false);
    }
  }, [chartRange, syncUrlSymbol, ticker]);

  useEffect(() => {
    const prev = lastMarketFetchRef.current;
    if (!prev) return;
    const sym = ticker.trim().toUpperCase();
    if (!TICKER_PATTERN.test(sym) || sym !== prev.sym) return;
    if (chartRange === prev.range) return;
    void loadMarket();
  }, [chartRange, loadMarket, ticker]);

  function onTickerKeyDown(e: React.KeyboardEvent<HTMLInputElement>) {
    if (e.key !== "Enter") return;
    e.preventDefault();
    void loadMarket();
  }

  function onFileInputChange(e: React.ChangeEvent<HTMLInputElement>) {
    const f = e.target.files?.[0] ?? null;
    setFileError(null);
    if (!f) {
      setFile(null);
      setFilePreviewUrl((prev) => {
        if (prev) URL.revokeObjectURL(prev);
        return null;
      });
      return;
    }
    if (f.size > MAX_CHART_IMAGE_BYTES) {
      setFileError(
        `Image is ${(f.size / (1024 * 1024)).toFixed(1)} MB. Maximum is ${MAX_CHART_IMAGE_BYTES / (1024 * 1024)} MB.`,
      );
      e.target.value = "";
      return;
    }
    setFile(f);
    setFilePreviewUrl((prev) => {
      if (prev) URL.revokeObjectURL(prev);
      return URL.createObjectURL(f);
    });
  }

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setBriefing(null);
    setResearchUrls([]);
    setMemoryPersistCode(null);
    setMemoryPersistDetail(null);
    setHoverPoints([]);
    setSignificantSessions([]);
    setCrosshairReason(null);
    const sym = ticker.trim().toUpperCase();
    if (!TICKER_PATTERN.test(sym)) {
      setError("Ticker format looks invalid. Fix the symbol and try again.");
      return;
    }

    agentAbortRef.current?.abort();
    agentAbortRef.current = new AbortController();
    const { signal } = agentAbortRef.current;

    setLoading(true);
    try {
      let chartB64: string | null = null;
      let mime = "image/png";
      if (file) {
        mime = file.type || "image/png";
        const dataUrl = await readFileAsDataUrl(file);
        const idx = dataUrl.indexOf("base64,");
        chartB64 = idx >= 0 ? dataUrl.slice(idx + 7) : dataUrl;
      }
      const body: Record<string, unknown> = {
        ticker: sym,
        price_move_pct: parseFloat(pct) || 0,
        briefing_template: briefingTemplate,
        yahoo_range: chartRange,
        chart_mime_type: mime,
      };
      if (chartB64) body.chart_image_base64 = chartB64;
      if (series.length > 0) body.ohlc = series;
      if (profile) body.company_profile = profile;

      const res = await fetch(`${API_URL}/agent/run`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal,
      });
      if (!res.ok) {
        const raw = await res.text();
        let msg = raw || res.statusText;
        try {
          const j = JSON.parse(raw) as { detail?: string | string[] };
          if (typeof j.detail === "string") msg = j.detail;
          else if (Array.isArray(j.detail)) msg = j.detail.map((d) => String(d)).join("; ");
        } catch {
          /* keep */
        }
        if (res.status === 503) {
          throw new Error(
            `${msg} If you are on production, ensure AGENT_ENABLED=true on the API host.`,
          );
        }
        throw new Error(msg);
      }
      const data = (await res.json()) as {
        briefing: string;
        hover_points?: HoverPoint[];
        significant_sessions?: SignificantSession[];
        series?: OhlcRow[];
        company_profile?: CompanyProfile | null;
        research_urls?: string[];
        memory_persist?: string | null;
        memory_persist_detail?: string | null;
      };
      setBriefing(data.briefing || "");
      setMemoryPersistCode(
        typeof data.memory_persist === "string" ? data.memory_persist : null,
      );
      setMemoryPersistDetail(
        typeof data.memory_persist_detail === "string" && data.memory_persist_detail.trim()
          ? data.memory_persist_detail.trim()
          : null,
      );
      setHoverPoints(data.hover_points || []);
      const ss = data.significant_sessions;
      if (Array.isArray(ss)) {
        const norm: SignificantSession[] = [];
        for (const x of ss) {
          if (x == null || typeof x !== "object") continue;
          const o = x as Record<string, unknown>;
          const date = String(o.date ?? "").slice(0, 10);
          if (date.length < 8) continue;
          norm.push({
            date,
            daily_return_pct:
              typeof o.daily_return_pct === "number"
                ? o.daily_return_pct
                : Number(o.daily_return_pct),
            close: typeof o.close === "number" ? o.close : Number(o.close),
          });
        }
        setSignificantSessions(norm);
      } else {
        setSignificantSessions([]);
      }
      const ru = data.research_urls;
      setResearchUrls(
        Array.isArray(ru)
          ? ru.filter((u): u is string => typeof u === "string" && u.startsWith("http"))
          : [],
      );
      if (data.series?.length) {
        setSeries((prev) =>
          prev.length > 0 && data.series!.length < prev.length ? prev : data.series!,
        );
      }
      if (data.company_profile) setProfile(data.company_profile);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      setError(err instanceof Error ? err.message : "Request failed");
    } finally {
      setLoading(false);
    }
  }

  async function copyBriefing() {
    if (briefing == null || briefing === "") return;
    try {
      await navigator.clipboard.writeText(briefing);
      setCopyDone(true);
      window.setTimeout(() => setCopyDone(false), 2000);
    } catch {
      setError("Could not copy to clipboard (permission denied).");
    }
  }

  function downloadBriefingMd() {
    if (briefing == null || briefing === "") return;
    const sym = ticker.trim().toUpperCase() || "briefing";
    const blob = new Blob([briefing], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${sym}-briefing.md`;
    a.click();
    URL.revokeObjectURL(url);
  }

  const desc = profile?.description?.trim() ?? "";
  const descLong = desc.length > PROFILE_DESC_COLLAPSE_AT;
  const descShown =
    !descLong || profileDescExpanded ? desc : `${desc.slice(0, PROFILE_DESC_COLLAPSE_AT)}…`;

  const spinClass = reduceMotion ? "" : "animate-spin ce-animate-spin";

  return (
    <div className="app-backdrop relative min-h-screen text-zinc-100">
      <div className="pointer-events-none fixed inset-0 ce-grid-mask opacity-[0.65]" aria-hidden />
      <div className="pointer-events-none fixed -left-40 top-24 h-80 w-80 rounded-full bg-[var(--accent)]/6 blur-3xl" aria-hidden />
      <div className="pointer-events-none fixed -right-24 bottom-40 h-72 w-72 rounded-full bg-indigo-500/8 blur-3xl" aria-hidden />

      <a
        href="#main-content"
        className="absolute left-0 top-0 z-[100] -translate-y-full rounded-br-xl bg-[var(--accent)] px-4 py-2 text-sm font-semibold text-[var(--accent-foreground)] transition focus:translate-y-0"
      >
        Skip to main content
      </a>

      <header className="sticky top-0 z-40 border-b border-[var(--border)] bg-[var(--background)]/78 backdrop-blur-2xl">
        <div className="mx-auto flex h-[3.65rem] max-w-7xl items-center justify-between gap-4 px-4 sm:px-8">
          <div className="flex min-w-0 items-center gap-3.5">
            <div className="relative">
              <span
                className="absolute -inset-0.5 rounded-2xl bg-gradient-to-br from-[var(--accent)]/50 to-indigo-400/25 opacity-75 blur-sm"
                aria-hidden
              />
              <span className="relative flex h-11 w-11 items-center justify-center rounded-2xl bg-gradient-to-br from-[var(--accent)] to-teal-600 text-sm font-bold tracking-tight text-[var(--accent-foreground)] shadow-lg shadow-[var(--accent-glow)]">
                CE
              </span>
            </div>
            <div className="min-w-0 leading-tight">
              <span className="block truncate text-sm font-bold tracking-tight text-white sm:text-[0.95rem]">
                CatalystIQ
              </span>
              <p className="hidden truncate text-[11px] text-zinc-500 sm:block">
                Market intelligence layer
              </p>
            </div>
          </div>
          <div className="flex max-w-[min(30rem,74vw)] shrink-0 flex-col items-end gap-2 sm:flex-row sm:items-center sm:gap-3">
            {health && (
              <div
                className="flex shrink-0 flex-wrap justify-end gap-1.5"
                aria-label="API health"
              >
                <Badge
                  tone={health.status === "ok" ? "success" : "danger"}
                  className="normal-case tracking-normal text-[10px]"
                >
                  {health.status === "ok"
                    ? "API live"
                    : health.status === "unreachable"
                      ? "API down"
                      : "API ?"}
                </Badge>
                <Badge
                  tone={health.agent_ready ? "success" : "warning"}
                  className="normal-case tracking-normal text-[10px]"
                >
                  {health.agent_ready ? "Agent ready" : "Agent off"}
                </Badge>
                {health.keys_configured?.database ? (
                  <Badge
                    tone={health.database_pool ? "success" : "neutral"}
                    className="normal-case tracking-normal text-[10px]"
                    title="Postgres pool for market_memory (see DATABASE_URL)"
                  >
                    {health.database_pool ? "DB pool" : "DB URL only"}
                  </Badge>
                ) : null}
              </div>
            )}
            <div
              className="max-w-[min(21rem,62vw)] truncate rounded-full border border-[var(--border)] bg-black/35 px-3.5 py-1.5 font-mono text-[11px] text-zinc-400 shadow-inner shadow-black/40"
              title={API_URL}
            >
              {apiDisplay}
            </div>
          </div>
        </div>
        <div className="ce-header-rule mx-auto max-w-7xl" />
      </header>

      {apiLocalWarning && (
        <div
          className="border-b border-amber-500/25 bg-gradient-to-r from-amber-950/50 via-amber-950/35 to-amber-950/50 px-4 py-2.5 text-center text-xs text-amber-100/95 backdrop-blur-sm sm:text-[13px]"
          role="status"
        >
          This site is not on localhost, but <code className="rounded-md bg-black/35 px-1.5 py-0.5 font-mono text-amber-200">NEXT_PUBLIC_API_URL</code>{" "}
          still points at a local dev server. Set it to your deployed API URL in production.
        </div>
      )}

      <main id="main-content" className="relative mx-auto max-w-7xl px-4 pb-24 pt-12 sm:px-8 sm:pt-16">
        <FadeIn className="mb-14 max-w-2xl space-y-5">
          <div className="inline-flex flex-wrap gap-2">
            <Badge tone="accent" className="normal-case tracking-normal font-medium">
              Vision + Tavily + Firecrawl
            </Badge>
            <Badge tone="neutral" className="normal-case tracking-normal font-medium">
              LangGraph · pgvector-ready
            </Badge>
          </div>
          <h1 className="text-[2rem] font-bold leading-[1.12] tracking-tight text-white sm:text-5xl sm:leading-[1.08]">
            <span className="bg-gradient-to-r from-white via-zinc-100 to-zinc-500 bg-clip-text text-transparent">
              Grounded equity briefings
            </span>
            <span className="mt-2 block text-lg font-medium text-zinc-400 sm:text-xl">
              Technicals,
              <span className="text-[var(--accent)]"> narratives</span>, and memory you can explore.
            </span>
          </h1>
          <p className="max-w-xl text-[15px] leading-relaxed text-zinc-400 sm:text-base">
            Load history, run the agent, and read catalyst notes in place on the chart. Every
            briefing can be grounded in sources and stored for similarity search on the next run.
          </p>
        </FadeIn>

        <div
          className="sr-only"
          aria-live="polite"
          aria-atomic="true"
        >
          {loadingMarket ? "Loading market data." : ""}
          {loading ? "Running agent." : ""}
        </div>

        <div className="grid gap-8 lg:grid-cols-12 lg:gap-10 xl:gap-12">
          <Stagger className="flex flex-col gap-8 lg:col-span-5">
            <StaggerItem>
              <Card interactive className="group">
                <div className="mb-6 flex items-start justify-between gap-3">
                  <div>
                    <SectionLabel>Market data</SectionLabel>
                    <h2 className="mt-1 text-lg font-bold tracking-tight text-white">
                      Symbol & load
                    </h2>
                  </div>
                  <Badge tone="accent" className="normal-case tracking-wide">
                    Step 1
                  </Badge>
                </div>
                <div className="flex flex-col gap-4 sm:flex-row sm:items-end">
                  <label className="flex min-w-0 flex-1 flex-col gap-2">
                    <span className="text-sm font-medium text-zinc-300">Ticker</span>
                    <Input
                      placeholder="e.g. AAPL"
                      value={ticker}
                      onChange={(e) => setTicker(e.target.value)}
                      onKeyDown={onTickerKeyDown}
                      autoComplete="off"
                      spellCheck={false}
                      aria-describedby="ticker-hint"
                      className="uppercase"
                      style={{ fontVariantNumeric: "tabular-nums" }}
                    />
                    <span id="ticker-hint" className="text-[11px] leading-snug text-zinc-500">
                      Enter loads from the URL sync. Press Enter here to fetch the chart.
                    </span>
                  </label>
                  <Button
                    type="button"
                    variant="secondary"
                    size="md"
                    className="w-full shrink-0 sm:w-auto"
                    onClick={() => void loadMarket()}
                    disabled={loadingMarket}
                  >
                    {loadingMarket ? (
                      <>
                        <span
                          className={`inline-block h-4 w-4 rounded-full border-2 border-zinc-600 border-t-zinc-100 ${spinClass}`}
                          aria-hidden
                        />
                        Loading…
                      </>
                    ) : (
                      "Load chart"
                    )}
                  </Button>
                </div>

                <div className="mt-6 flex flex-col gap-3 border-t border-[var(--border)] pt-6">
                  <span className="text-sm font-medium text-zinc-300">Chart range</span>
                  <PillToggleGroup
                    aria-label="Yahoo Finance history window"
                    options={[
                      { value: "6mo", label: "6M" },
                      { value: "1y", label: "1Y" },
                      { value: "2y", label: "2Y" },
                      { value: "5y", label: "5Y" },
                    ]}
                    value={chartRange}
                    onChange={setChartRange}
                  />
                  <p className="text-[11px] leading-snug text-zinc-500">
                    After the first successful load, switching the window refetches and re-fits the axis
                    to that history.
                  </p>
                </div>

                <div className="mt-6 border-t border-[var(--border)] pt-6">
                  <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                    <span className="text-sm font-medium text-zinc-300">Watchlist</span>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={addToWatchlist}
                      disabled={
                        !ticker.trim() || !TICKER_PATTERN.test(ticker.trim().toUpperCase())
                      }
                      className="text-[var(--accent)] hover:text-teal-300"
                    >
                      Add ticker
                    </Button>
                  </div>
                  {watchlist.length === 0 ? (
                    <p className="text-xs leading-relaxed text-zinc-500">
                      Store quick picks in this browser — one tap to pull a symbol back into the field.
                    </p>
                  ) : (
                    <ul className="flex flex-wrap gap-2" aria-label="Saved tickers">
                      {watchlist.map((s) => (
                        <li key={s}>
                          <span className="inline-flex items-center gap-0.5 rounded-full border border-[var(--border)] bg-black/30 py-1 pl-3 pr-1 ring-1 ring-white/[0.03]">
                            <button
                              type="button"
                              className="font-mono text-xs font-semibold text-zinc-200 transition hover:text-[var(--accent)]"
                              onClick={() => setTicker(s)}
                            >
                              {s}
                            </button>
                            <button
                              type="button"
                              className="flex h-7 w-7 items-center justify-center rounded-full text-zinc-500 transition hover:bg-white/10 hover:text-zinc-200"
                              aria-label={`Remove ${s} from watchlist`}
                              onClick={() => removeFromWatchlist(s)}
                            >
                              ×
                            </button>
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </Card>
            </StaggerItem>

            {marketError ? (
              <StaggerItem>
                <div
                  className="rounded-2xl border border-amber-500/35 bg-gradient-to-br from-amber-950/45 to-amber-950/25 px-5 py-4 text-sm leading-relaxed text-amber-100 shadow-[var(--shadow-card)] backdrop-blur-md"
                  role="status"
                  aria-live="polite"
                >
                  <div className="flex items-start gap-3">
                    <span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-amber-500/15 text-lg" aria-hidden>!</span>
                    <div className="min-w-0">
                      <p className="font-semibold text-amber-100">Market notice</p>
                      <p className="mt-1.5 text-amber-100/88">{marketError}</p>
                      <p className="mt-3 text-xs text-amber-200/55">
                        Yahoo supplies prices; Finnhub only enriches the company header when configured.
                      </p>
                    </div>
                  </div>
                </div>
              </StaggerItem>
            ) : null}

            {profile ? (
              <StaggerItem>
                <Card className="overflow-hidden p-0" interactive>
                  <div className="relative border-b border-[var(--border)] bg-gradient-to-r from-black/55 via-black/25 to-transparent px-6 py-5">
                    <div className="ce-glow-line absolute inset-x-0 top-0 h-px opacity-60" aria-hidden />
                    <div className="flex gap-4">
                      {profile.logo && !logoFailed ? (
                        // eslint-disable-next-line @next/next/no-img-element -- remote Finnhub logo URL
                        <img
                          src={profile.logo}
                          alt=""
                          width={56}
                          height={56}
                          className="h-14 w-14 shrink-0 rounded-2xl bg-black/35 object-contain ring-2 ring-[var(--border-strong)] shadow-lg"
                          onError={() => setLogoFailed(true)}
                        />
                      ) : (
                        <div
                          className="flex h-14 w-14 shrink-0 items-center justify-center rounded-2xl bg-gradient-to-br from-zinc-700 to-zinc-900 text-xl font-bold text-zinc-100 ring-2 ring-[var(--border)] shadow-inner"
                          aria-hidden
                        >
                          {profileInitial}
                        </div>
                      )}
                      <div className="min-w-0 flex-1">
                        <h2 className="truncate text-lg font-bold tracking-tight text-white">
                          {profile.name}
                        </h2>
                        <p className="mt-1 font-mono text-sm font-medium text-[var(--accent)]">
                          {profile.symbol}
                        </p>
                      </div>
                    </div>
                  </div>
                  <div className="px-6 py-6">
                    <dl className="grid gap-5 sm:grid-cols-2">
                      {(
                        [
                          ["Sector", profile.sector],
                          ["Industry", profile.industry],
                          ["Market cap", profile.market_cap],
                          ["P/E", profile.pe_ratio],
                        ] as const
                      ).map(([label, val]) => (
                        <div key={label} className="min-w-0">
                          <dt className="text-[11px] font-semibold uppercase tracking-wider text-zinc-500">
                            {label}
                          </dt>
                          <dd className="mt-1 truncate text-sm font-medium text-zinc-200">
                            {val || "—"}
                          </dd>
                        </div>
                      ))}
                    </dl>
                    {desc ? (
                      <div className="mt-6 border-t border-[var(--border)] pt-6">
                        <p className="text-sm leading-relaxed text-zinc-400">{descShown}</p>
                        {descLong ? (
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            className="mt-2 text-[var(--accent)] hover:text-teal-300"
                            onClick={() => setProfileDescExpanded((v) => !v)}
                          >
                            {profileDescExpanded ? "Show less" : "Show more"}
                          </Button>
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                </Card>
              </StaggerItem>
            ) : null}

            <StaggerItem>
              <Card interactive className="border-[var(--border)]">
                <div className="mb-6 flex items-start justify-between gap-3">
                  <div>
                    <SectionLabel>Agent pipeline</SectionLabel>
                    <h2 className="mt-1 text-lg font-bold text-white">Run briefing</h2>
                  </div>
                  <Badge tone="accent" className="normal-case tracking-wide">
                    Step 2
                  </Badge>
                </div>
                <div className="mb-6 rounded-2xl border border-[var(--border)] bg-black/35 p-4 shadow-inner shadow-black/35">
                  <p className="text-xs font-semibold text-zinc-300">Briefing lens</p>
                  <p className="mt-1 text-[11px] leading-snug text-zinc-500">
                    Influences Tavily query emphasis and downstream analyst instructions for the LLM.
                  </p>
                  <div className="mt-4">
                    <PillToggleGroup
                      aria-label="Briefing template"
                      options={[
                        { value: "default", label: "Balanced" },
                        { value: "earnings", label: "Earnings" },
                        { value: "macro", label: "Macro" },
                        { value: "technical", label: "Technical" },
                      ]}
                      value={briefingTemplate}
                      onChange={setBriefingTemplate}
                    />
                  </div>
                </div>
                <form onSubmit={onSubmit} className="flex flex-col gap-5">
                  <label className="flex flex-col gap-2">
                    <span className="text-sm font-medium text-zinc-300">Move context (%)</span>
                    <Input
                      type="number"
                      step="0.05"
                      value={pct}
                      onChange={(e) => setPct(e.target.value)}
                    />
                    <span className="text-[11px] text-zinc-500">
                      Only trading days where |1d move| is <strong>strictly greater</strong> than this value
                      are flagged: Tavily + the briefing focus on those dates. If nothing in the chart window
                      exceeds it, the agent explains that and pivots to the largest moves in the tape. After a
                      briefing, matching sessions show <strong>arrow markers</strong> on the chart; the hover
                      note at the bottom appears <strong>only</strong> on those days when a catalyst line
                      exists (no placeholder).
                    </span>
                    <span className="text-[11px] text-zinc-600">
                      Press Enter in the ticker field to load market data; use &quot;Run briefing&quot; to
                      submit this form.
                    </span>
                  </label>

                  <label className="flex flex-col gap-2">
                    <span className="text-sm font-medium text-zinc-300">Optional chart image</span>
                    <span className="text-xs text-zinc-500">
                      PNG, JPEG, or WebP — max {MAX_CHART_IMAGE_BYTES / (1024 * 1024)} MB. Sent to Gemini
                      vision for sharper context than tape alone.
                    </span>
                    <input
                      type="file"
                      accept="image/png,image/jpeg,image/webp"
                      className="mt-1 text-xs text-zinc-400 file:mr-4 file:cursor-pointer file:rounded-xl file:border-0 file:bg-[var(--surface-elevated)] file:px-4 file:py-2.5 file:text-sm file:font-semibold file:text-zinc-100 file:ring-1 file:ring-[var(--border-strong)] hover:file:bg-[var(--surface-hover)]"
                      onChange={onFileInputChange}
                    />
                    {fileError && (
                      <p className="text-xs text-red-300" role="alert">
                        {fileError}
                      </p>
                    )}
                    {file && !fileError && (
                      <div className="mt-2 flex items-start gap-3 rounded-xl border border-[var(--border)] bg-black/35 p-3">
                        {filePreviewUrl && (
                          // eslint-disable-next-line @next/next/no-img-element -- blob preview
                          <img
                            src={filePreviewUrl}
                            alt=""
                            className="h-16 w-auto max-w-[40%] rounded-xl object-contain ring-2 ring-[var(--border)]"
                          />
                        )}
                        <div className="min-w-0 text-xs text-zinc-400">
                          <p className="truncate font-semibold text-zinc-100">{file.name}</p>
                          <p className="mt-1 font-mono text-[11px] text-zinc-500">
                            {(file.size / 1024).toFixed(0)} KB
                            {file.type ? ` · ${file.type}` : ""}
                          </p>
                        </div>
                      </div>
                    )}
                  </label>

                  <Button
                    type="submit"
                    variant="primary"
                    size="lg"
                    className="w-full"
                    disabled={loading}
                  >
                    {loading ? (
                      <>
                        <span
                          className={`inline-block h-4 w-4 rounded-full border-2 border-black/25 border-t-[var(--accent-foreground)] ${spinClass}`}
                          aria-hidden
                        />
                        Running agent…
                      </>
                    ) : (
                      "Run briefing"
                    )}
                  </Button>
                </form>
              </Card>
            </StaggerItem>

            {error ? (
              <StaggerItem>
                <div
                  className="rounded-2xl border border-red-500/40 bg-gradient-to-br from-red-950/50 to-red-950/22 px-5 py-4 text-sm text-red-100 shadow-[var(--shadow-card)] backdrop-blur-md"
                  role="alert"
                  aria-live="assertive"
                >
                  <p className="font-semibold text-red-200">Something went wrong</p>
                  <p className="mt-1.5 text-red-100/90">{error}</p>
                </div>
              </StaggerItem>
            ) : null}
          </Stagger>

          <FadeIn className="flex flex-col gap-8 lg:col-span-7">
            {series.length > 0 ? (
              <Card className="overflow-hidden p-0" interactive>
                <div className="relative flex flex-wrap items-end justify-between gap-3 border-b border-[var(--border)] bg-gradient-to-r from-black/40 via-transparent to-black/20 px-6 py-5">
                  <div className="ce-glow-line absolute inset-x-8 top-0 h-px opacity-50" aria-hidden />
                  <div className="min-w-0">
                    <SectionLabel>Price discovery</SectionLabel>
                    <h2 className="mt-1 text-base font-bold tracking-tight text-white">
                      Daily close · {chartSymbol}
                    </h2>
                    {lastCloseStats && (
                      <div className="mt-2 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-sm">
                        <span className="font-mono text-lg text-zinc-100 tabular-nums">
                          ${formatUsd(lastCloseStats.close)}
                        </span>
                        {lastCloseStats.changePct != null && (
                          <span
                            className={
                              lastCloseStats.changePct >= 0
                                ? "font-medium text-emerald-400"
                                : "font-medium text-rose-400"
                            }
                          >
                            {lastCloseStats.changePct >= 0 ? "+" : ""}
                            {lastCloseStats.changePct.toFixed(2)}% vs prior close
                          </span>
                        )}
                        <span className="text-xs text-zinc-500">
                          as of {lastCloseStats.date.slice(0, 10)}
                        </span>
                      </div>
                    )}
                  </div>
                  <div className="text-right text-xs text-zinc-500">
                    <p className="font-medium text-zinc-400">
                      {series.length} sessions ·{" "}
                      {chartRange === "6mo"
                        ? "6M"
                        : chartRange === "1y"
                          ? "1Y"
                          : chartRange === "5y"
                            ? "5Y"
                            : "2Y"}{" "}
                      daily
                    </p>
                    {chartDateSpan ? (
                      <p className="mt-1 font-mono text-[11px] text-zinc-600">
                        {chartDateSpan.from} → {chartDateSpan.to}
                      </p>
                    ) : null}
                  </div>
                </div>
                <div className="ce-chart-shell relative px-2 pb-3 pt-3 sm:px-4">
                  <div
                    ref={chartWrapRef}
                    className="w-full min-h-[440px] rounded-xl ring-1 ring-white/[0.04]"
                    role="img"
                    aria-label={`Daily closing price chart for ${chartSymbol}, ${series.length} sessions.`}
                  />
                  {crosshairReason ? (
                    <div className="pointer-events-none absolute bottom-7 left-7 right-7 z-10 rounded-2xl border border-[var(--border)] bg-black/85 px-5 py-4 text-xs leading-relaxed text-zinc-200 shadow-2xl shadow-black/60 backdrop-blur-xl">
                      <div className="ce-glow-line mb-2 h-px w-12 opacity-80" aria-hidden />
                      <span className="text-zinc-100">{crosshairReason}</span>
                    </div>
                  ) : null}
                </div>
              </Card>
            ) : (
              <Card className="flex min-h-[300px] flex-col items-center justify-center gap-4 border-dashed border-[var(--border-strong)] bg-black/25 py-16 text-center transition hover:border-[var(--border-hover)]">
                <div className="rounded-2xl bg-gradient-to-br from-zinc-800/80 to-zinc-900/40 p-5 ring-2 ring-[var(--border)]">
                  <svg
                    className="h-9 w-9 text-zinc-500"
                    fill="none"
                    viewBox="0 0 24 24"
                    stroke="currentColor"
                    strokeWidth={1.5}
                    aria-hidden
                  >
                    <path
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      d="M3 13.125C3 12.504 3.504 12 4.125 12h2.25c.621 0 1.125.504 1.125 1.125v6.75C7.5 20.496 6.996 21 6.375 21h-2.25A1.125 1.125 0 013 19.875v-6.75zM9.75 8.625c0-.621.504-1.125 1.125-1.125h2.25c.621 0 1.125.504 1.125 1.125v11.25c0 .621-.504 1.125-1.125 1.125h-2.25a1.125 1.125 0 01-1.125-1.125V8.625zM16.5 4.125c0-.621.504-1.125 1.125-1.125h2.25C20.496 3 21 3.504 21 4.125v15.75c0 .621-.504 1.125-1.125 1.125h-2.25a1.125 1.125 0 01-1.125-1.125V4.125z"
                    />
                  </svg>
                </div>
                <div className="max-w-sm space-y-2 px-6">
                  <p className="text-sm font-semibold text-zinc-200">No chart yet</p>
                  <p className="text-xs leading-relaxed text-zinc-500">
                    Enter a symbol and hit <span className="text-zinc-300">Load chart</span>{" "}
                    (or press <span className="text-zinc-300">Enter</span>) to pull history and the
                    optional company card.
                  </p>
                </div>
              </Card>
            )}

            {briefing !== null && (
              <Card className="overflow-hidden p-0" interactive>
                <div className="flex flex-wrap items-center justify-between gap-4 border-b border-[var(--border)] bg-gradient-to-r from-black/45 via-black/20 to-transparent px-6 py-5">
                  <div className="min-w-0">
                    <SectionLabel>Briefing</SectionLabel>
                    <h2 className="mt-1 text-lg font-bold text-white">Agent output</h2>
                    {explainMemoryPersist(memoryPersistCode) ? (
                      <div className="mt-2 space-y-1">
                        <p
                          className={
                            memoryPersistCode === "saved"
                              ? "text-xs text-emerald-400/90"
                              : "text-xs text-amber-200/90"
                          }
                        >
                          {explainMemoryPersist(memoryPersistCode)}
                        </p>
                        {memoryPersistCode === "failed" && memoryPersistDetail ? (
                          <p className="break-words rounded-lg bg-black/35 px-2 py-1.5 font-mono text-[11px] leading-snug text-amber-100/95">
                            {memoryPersistDetail}
                          </p>
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                  {briefing !== "" && (
                    <div className="flex flex-wrap gap-2">
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={() => void copyBriefing()}
                      >
                        {copyDone ? "Copied ✓" : "Copy markdown"}
                      </Button>
                      <Button type="button" variant="secondary" size="sm" onClick={downloadBriefingMd}>
                        Download .md
                      </Button>
                    </div>
                  )}
                </div>
                <article className="ce-prose-markdown max-w-none px-6 py-7 text-sm leading-relaxed text-zinc-300 [&_a]:font-medium [&_a]:text-[var(--accent)] [&_a]:underline [&_a]:decoration-[var(--accent)]/40 [&_a]:underline-offset-2 hover:[&_a]:text-teal-300 [&_code]:rounded-lg [&_code]:border [&_code]:border-[var(--border)] [&_code]:bg-black/40 [&_code]:px-1.5 [&_code]:py-0.5 [&_code]:font-mono [&_code]:text-[0.8rem] [&_h1]:text-xl [&_h1]:font-bold [&_h1]:text-white [&_h2]:mt-8 [&_h2]:border-b [&_h2]:border-[var(--border)] [&_h2]:pb-2 [&_h2]:text-lg [&_h2]:font-bold [&_h2]:text-zinc-50 [&_h2]:first:mt-0 [&_h3]:mt-6 [&_h3]:text-sm [&_h3]:font-bold [&_h3]:text-zinc-200 [&_li]:my-1.5 [&_p]:my-3 [&_ol]:my-3 [&_ol]:list-decimal [&_ol]:pl-5 [&_strong]:font-semibold [&_strong]:text-white [&_ul]:my-3 [&_ul]:list-disc [&_ul]:pl-5">
                  <ReactMarkdown>{briefing}</ReactMarkdown>
                </article>
              </Card>
            )}

            {researchUrls.length > 0 && (
              <Card interactive variant="muted" className="!p-5 sm:!p-6">
                <SectionLabel>Discovery</SectionLabel>
                <h2 className="mt-1 text-base font-bold text-white">Research URLs</h2>
                <p className="mt-1 text-xs leading-relaxed text-zinc-500">
                  Sources Tavily surfaced; Firecrawl may have pulled full text for the briefing.
                </p>
                <ul className="mt-4 space-y-2.5">
                  {researchUrls.map((u) => (
                    <li key={u} className="min-w-0 text-sm">
                      <a
                        href={u}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="break-all font-medium text-[var(--accent)] transition hover:text-teal-300"
                      >
                        {u}
                      </a>
                    </li>
                  ))}
                </ul>
              </Card>
            )}

            {briefing !== null && briefing !== "" && (
              <Card variant="inset" className="border-[var(--border-strong)] !p-5">
                <SectionLabel>Trust</SectionLabel>
                <h2 className="mt-1 text-base font-bold text-white">How to read this output</h2>
                <ul className="mt-3 list-disc space-y-2 pl-5 text-xs leading-relaxed text-zinc-400">
                  <li>
                    Briefings are model synthesis over retrieved snippets—they can be incomplete,
                    wrong, or stale relative to the market.
                  </li>
                  <li>
                    Chart hover notes are hypotheses for specific sessions; verify against primary
                    sources before any decision.
                  </li>
                  <li>This tool is not investment advice and implies no fiduciary duty.</li>
                </ul>
              </Card>
            )}
          </FadeIn>
        </div>
      </main>

      <footer className="border-t border-[var(--border)] bg-black/30 py-10 text-center backdrop-blur-sm">
        <div className="mx-auto max-w-7xl px-4 sm:px-8">
          <p className="text-[13px] font-medium text-zinc-500">
            CatalystIQ — research assist, not investment advice.
          </p>
          <p className="mx-auto mt-2 max-w-lg text-xs leading-relaxed text-zinc-600">
            Outputs may omit material facts. Always verify catalysts and filings independently.
          </p>
        </div>
      </footer>
    </div>
  );
}

export default function HomePage() {
  return (
    <Suspense fallback={<PageFallback />}>
      <HomeInner />
    </Suspense>
  );
}

function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result));
    r.onerror = () => reject(r.error);
    r.readAsDataURL(file);
  });
}
