from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    openrouter_api_key: str = ""
    #: OpenAI-compatible base (no trailing /chat/completions).
    openrouter_api_base: str = "https://openrouter.ai/api/v1"
    #: Model id on OpenRouter — default is a low-$/token option; override in .env.
    #: Other frugal picks: qwen/qwen3.5-flash-02-23, google/gemini-2.0-flash-001. Free tiers: *:free (rate limits).
    openrouter_model: str = "google/gemini-2.0-flash-lite-001"
    #: Optional — OpenRouter recommends for rankings on https://openrouter.ai/
    openrouter_http_referer: str = ""
    openrouter_app_name: str = "ContextEngine"

    google_api_key: str = ""
    finnhub_api_key: str = ""
    tavily_api_key: str = ""
    firecrawl_api_key: str = ""
    database_url: str = ""
    # asyncpg TLS: omit ("") → respect sslmode inside DATABASE_URL only.
    # "require" forces ssl=True for hosts that omit sslmode. "disable" skips TLS (local-only).
    database_ssl: str = ""

    #: Rough cap on prompt + max_tokens (lower max_tokens = fewer billed output tokens).
    openrouter_total_token_budget: int = 24000
    openrouter_budget_buffer_tokens: int = 256
    openrouter_completion_ceiling_briefing: int = 2048
    #: Hover JSON can list many dated reasons; keep headroom so responses are not truncated mid-JSON.
    openrouter_completion_ceiling_json: int = 1536
    openrouter_min_completion_tokens: int = 512
    #: Pause before the second chat call (briefing + hover JSON) to reduce 429 bursts.
    openrouter_delay_before_second_call_sec: float = 3.0
    #: Retries on HTTP 429 / 503 with exponential backoff (respects Retry-After when present).
    openrouter_rate_limit_retries: int = 8
    openrouter_rate_limit_retry_base_sec: float = 4.0
    #: Minimum seconds to wait on 429/503 when the API omits Retry-After.
    openrouter_rate_limit_min_wait_sec: float = 4.0
    #: If true, skip the second OpenRouter call (chart hover JSON) and use heuristic points.
    openrouter_skip_hover_llm: bool = False
    # Current stable multimodal id — gemini-1.5-* is deprecated (404 / failed requests in AI Studio).
    gemini_model: str = "gemini-2.5-flash"
    # Use a model listed for embedContent in AI Studio — text-embedding-004 often 404 on v1beta.
    gemini_embedding_model: str = "gemini-embedding-001"
    embedding_dim: int = 1536
    embedding_max_chars: int = 12000

    tavily_max_urls: int = 3
    #: Second-pass Tavily: one query per chart-hover date for tighter session reasons.
    tavily_hover_per_date: bool = True
    tavily_hover_max_results: int = 2
    tavily_hover_max_concurrent: int = 3
    tavily_hover_excerpt_chars_per_date: int = 900

    db_pool_max: int = 10

    # When false: service stays up for /health but skips DB pool + graph (no external API usage).
    agent_enabled: bool = True

    # Comma-separated browser origins allowed to call this API (e.g. https://your-app.vercel.app).
    cors_origins: str = ""


settings = Settings()
