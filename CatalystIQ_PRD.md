# PRD: CatalystIQ - AI Market Intelligence Agent

## 1. Executive Summary
**CatalystIQ** is an autonomous AI agent designed to bridge the gap between technical market data and semantic real-world context. It provides traders with an "Intelligence Layer" that explains the *why* behind market movements by correlating price action with global news sentiment.

## 2. Problem Statement
Traders suffer from "Context Switching Fatigue." They see a volatility spike on a chart (Technical) but must manually hunt through news outlets (Fundamental) to find the cause. This delay leads to reactive rather than proactive trading.

## 3. Target Audience
- High-frequency and retail traders.
- AI Engineers looking for modular, agentic system designs.
- Fintech stakeholders interested in "Software 3.0" implementations.

## 4. Key Features
### 4.1. Vision-Based Chart Analysis
- **Service:** Gemini 1.5 Flash (via Google AI Studio).
- **Function:** Interprets real-time chart screenshots to identify trends, support/resistance, and volatility clusters.

### 4.2. Automated Deep Research & Extraction
- **Discovery Service:** Tavily AI (Search).
- **Extraction Service:** **Firecrawl**.
- **Function:** Tavily identifies relevant news URLs; **Firecrawl** bypasses bot protections to scrape those pages into clean, LLM-optimized Markdown.

### 4.3. Agentic Reasoning Loop
- **Service:** Routed models (via OpenRouter).
- **Function:** A stateful agent (LangGraph) that synthesizes visual technical patterns with extracted news narratives to provide a "Contextual Briefing."

## 5. Technical Stack (2026 "Zero-Dollar" Architecture)
| Layer | Technology | Provider |
| :--- | :--- | :--- |
| **Frontend** | Next.js 15, Tailwind CSS | Vercel (CLI Deployment) |
| **Backend** | FastAPI, Docker | Hugging Face Spaces |
| **Orchestration** | LangGraph | Open Source |
| **Database** | PostgreSQL + pgvector | Neon.tech |
| **Search** | Tavily AI | Tavily |
| **Web Extraction**| **Firecrawl** | Firecrawl |
| **LLM (Vision)** | Gemini 1.5 Flash | Google AI Studio |
| **LLM (Logic)** | OpenAI-compatible chat | OpenRouter |
| **Data API** | Yahoo Finance (OHLC) + Finnhub (profile) | Yahoo / Finnhub |

## 6. System Architecture
1. **Trigger:** A price movement exceeds a 1.5% threshold (Finnhub / OANDA).
2. **Vision Task:** Agent captures a chart snippet; Gemini describes the technical pattern.
3. **Research Task:** Tavily searches for "Breaking News" related to the asset.
4. **Extraction Task:** **Firecrawl** scrapes identified sources and returns clean Markdown.
5. **Synthesis:** OpenRouter-hosted LLM combines technicals and fundamentals into a natural language briefing.
6. **Persistence:** The event and its "reasoning" are stored in Neon (pgvector) for historical pattern matching and semantic retrieval.

## 7. Success Metrics
- **Performance:** End-to-end reasoning cycle under 3 seconds.
- **Accuracy:** High correlation between detected volatility and news justification.
- **Cost Efficiency:** $0.00 monthly operating cost for the prototype phase.
