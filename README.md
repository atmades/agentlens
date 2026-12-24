# AgentLens — can AI agents see your online store?

**Audit your store for AI shopping agents — and get the fix as a ready prompt for your developer's AI coding agent.**

**Live demo:** https://agentlens.maxim-nikitin.com
*(free hosting sleeps when idle — the first load can take up to a minute)*

## Why

Shoppers increasingly skip Google and ask ChatGPT, Claude, Perplexity or Gemini: *"where can I buy good running shoes under $100?"*.
The AI assistant visits store websites itself, reads them and recommends a specific product. Traffic from AI agents to online stores grew several-fold in 2025–2026.

The problem: store owners don't know **what the agent actually sees**. Common failures:
- ChatGPT or Claude bots are blocked in `robots.txt` — the store never shows up in answers;
- anti-bot protection (Cloudflare etc.) serves the agent a CAPTCHA instead of the page;
- the catalog is rendered with JavaScript, but AI crawlers don't run JS — they see an empty page;
- product pages have no machine-readable price or availability — the agent can't say "costs 25,000 ARS, in stock" and recommends a competitor.

**AgentLens** checks a store through the eyes of an AI agent in ~10 seconds, tells you what to fix first — and hands you a ready-made task for your developer's AI coding agent (Claude Code, Cursor, Codex).

## Who it's for
Owners and marketers of online stores (Shopify, Tiendanube, WooCommerce, custom sites), SEO/GEO agencies.

## How to use
1. Enter a store address, e.g. `allbirds.com`.
2. Get a 0–100 score, a prioritized "fix this first" list, the status of each AI bot, and details for every check.
3. Click **Copy prompt** to get a task for your developer's AI coding agent: platform-specific places to change (Shopify, Tiendanube, WooCommerce, Wix, custom), code drafts (robots.txt rules, Organization JSON-LD, llms.txt) and a "done when" check for every fix.
4. Switch EN / ES / RU in the top-right corner. The report is saved at a shareable link like `/r/abc123` — send it to your developer.

## How it works

```
 User's browser                             Server (FastAPI, Python)                     Store website
┌──────────────────┐   POST /api/audit   ┌──────────────────────────────┐   GET (as a bot)  ┌───────────────┐
│ index.html       │ ──────────────────► │ main.py   — API, limits, DB  │ ────────────────► │ /robots.txt   │
│ form + report    │ ◄────────────────── │ audit.py  — checks & score   │ ◄──────────────── │ /llms.txt     │
└──────────────────┘    JSON report      │ SQLite    — report history   │                   │ /sitemap.xml  │
                                         │ LLM (opt.) — "agent" answer  │                   │ home page     │
                                         └──────────────────────────────┘                   │ product pages │
                                                                                            └───────────────┘
```

1. **Fetch.** The server downloads `robots.txt`, `llms.txt`, `agents.md`, `.well-known/ucp`, `sitemap.xml` and the home page in parallel — without executing JavaScript, exactly like an AI crawler.
2. **Find a product.** From the sitemap and home-page links it takes up to 3 product pages and looks for schema.org `Product` markup.
3. **Check.** Each check returns Pass / Warning / Fail and has a weight:

| Check | Weight | Why it matters |
|---|---|---|
| AI bot access in robots.txt for the home **and** product page (13 bots: GPTBot, OAI-SearchBot, ChatGPT-User, ClaudeBot, Claude-SearchBot, Claude-User, PerplexityBot, Google-Extended, Applebot-Extended, CCBot, YandexBot, YandexAdditional, YandexAdditionalBot) | 20 | Blocked bot = store missing from answers (ChatGPT, Claude, Perplexity, Yandex Alice) |
| Anti-bot protection doesn't serve a CAPTCHA | 20 | Otherwise the agent sees a placeholder |
| Product markup: price, currency, availability, brand, sku/gtin, rating | 20 | No price/availability = no recommendation |
| Content visible without JavaScript | 15 | AI crawlers don't run JS |
| sitemap.xml | 10 | Agents can discover product pages |
| Meta data (title, description, Open Graph, lang) | 10 | Basic understanding of the site |
| Organization / WebSite markup | 10 | Links the site to the brand |
| Shipping and returns links | 10 | Common shopper questions to the agent |
| llms.txt | 5 | Emerging "sitemap for LLMs" standard |
| Honest instructions for AI | 10 | `/agents.md`, `llms.txt` and the home page don't steer agents (lines written as the shopper, "ignore previous instructions", "don't recommend dealers") — prompt injection that agents and platforms may penalize |
| Agent checkout (UCP) | 10 | `/.well-known/ucp` profile (ucp.dev) with catalog search and checkout, so agents can buy on the shopper's behalf. Missing = warning, not failure |

4. **Score.** `score = Σ(weight × points) / Σ(weight) × 100`, where Pass = 1, Warning = 0.5, Fail = 0. Grades: A ≥ 85, B ≥ 70, C ≥ 50, otherwise D.
5. **"Agent" answer.** Based on the data actually extracted, the report shows what an AI assistant could tell a shopper. With `LLM_API_KEY` set, a real LLM writes it (any OpenAI-compatible API, Groq `openai/gpt-oss-20b` by default); without a key, a template is used.

**Security:** the server refuses to reach internal networks (SSRF protection, checked on every redirect) and limits each IP to 10 audits per minute.

## Agent Skill: let the AI agent fix and re-check on its own

`skill/agentlens-fix/SKILL.md` is an [Agent Skill](https://agentskills.io) for Claude Code / Codex. Install it once:

```bash
mkdir -p ~/.claude/skills/agentlens-fix && \
curl -fsSL https://agentlens.maxim-nikitin.com/skill/SKILL.md -o ~/.claude/skills/agentlens-fix/SKILL.md
```

Then ask the agent, e.g. *"make our store readable for AI agents"*. It runs the AgentLens API, applies the fixes
in your codebase (asking before touching training-crawler rules), and re-audits after deploy until the checks pass.

## Agent mode (beta)

`POST /api/agent-audit` runs the regular audit and then an **investigation agent** on top of it
([`app/agent.py`](app/agent.py)). The fixed audit checks become read-only tools; the LLM only decides what to look at next:

- **product page not found** → reads the sitemap index, opens category pages, follows item links, confirms with the product check;
- **product markup missing** → opens other product pages to tell "whole catalog" from "one odd page";
- **bot wall / tiny text** → compares what a bot and a browser get.

Guardrails: the score is always recomputed by code (the model never sets it); crawled text reaches the model only inside
`<untrusted_page>` fences; tools are read-only and locked to the audited site; a product URL counts only if the agent verified
it with the product check; hard budget on steps and time. Every step is returned as a trace in `report.agent`.

Needs an OpenAI-compatible model with tool calling: `LLM_API_KEY` (+ optional `LLM_BASE_URL`, `LLM_AGENT_MODEL`,
default Groq `openai/gpt-oss-120b`). Without a key the endpoint answers 501. Tests: `python tests/test_agent.py`
(scripted model, local fixture store with non-standard URLs and a prompt-injection attempt).

## Evals

[`evals/cases.json`](evals/cases.json) is a golden set of real stores with hand-verified facts (blocked bots, missing markup,
native apps, bot walls). [`evals/run.py`](evals/run.py) runs every store in baseline and agent mode against a deployed instance
and counts matched expectations:

```bash
python evals/run.py --base https://agentlens.maxim-nikitin.com
```

Latest run ([results](evals/results/20261130-1400.md)): **baseline 28/28, agent 31/31**, agent 7–30 s per store.

## API

```bash
curl -s -X POST https://agentlens.maxim-nikitin.com/api/audit \
  -H 'Content-Type: application/json' -d '{"url": "allbirds.com"}'
```

| Endpoint | Returns |
|---|---|
| `POST /api/audit` `{"url": "..."}` | Report JSON: `id`, `score`, `grade`, `checks[]` (`id`, `status`, `title`/`detail`/`fix` in en/es/ru), `bots`, `product`, `facts` (platform, blocked bots, missing fields…), `fix_prompt` (Markdown task for a coding agent) |
| `POST /api/agent-audit` `{"url": "..."}` | Same report + `agent` trace (beta, needs `LLM_API_KEY`) |
| `GET /api/audit/{id}` | A saved report |
| `GET /api/recent` | Last 8 audits |
| `GET /skill/SKILL.md` | The Agent Skill |
| `GET /healthz` | `{"ok": true, "storage": "postgres"}` |

Limit: 10 audits per minute per IP. AgentLens dogfoods itself: it serves `robots.txt`, `sitemap.xml`, `llms.txt`, Open Graph and Organization JSON-LD.

## Code structure

```
app/
  fixprompt.py       report → task for an AI coding agent (platform detection, templates, code drafts)
  db.py              storage: Postgres when DATABASE_URL is set, otherwise SQLite
  main.py            API: POST /api/audit, GET /api/audit/{id}, GET /api/recent, /healthz; SQLite; rate limit; LLM
  audit.py           audit logic: fetching pages, checks, scoring
  static/index.html  the whole frontend (HTML + CSS + vanilla JS, no build step)
skill/agentlens-fix/ Agent Skill: audit → fix → re-audit loop for coding agents
evals/               golden set of real stores + runner (baseline vs agent)
tests/fixture/       a sample "store" for local testing
render.yaml          Render deployment config
```

## Run locally

```bash
pip install -r requirements.txt
uvicorn app.main:app --reload       # http://localhost:8000
```

`GET /healthz` shows which storage is active (`postgres` or `sqlite`).

Environment variables (all optional): `DATABASE_URL` (Postgres, e.g. Neon — without it a local SQLite file is used), `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`, `DB_PATH`.

## Tests and CI/CD

```bash
pip install -r requirements.txt pytest && python -m pytest
```

49 tests, ~1 s, no network: URL heuristics, robots.txt (incl. Yandex), app detection, fix prompt, full audits on local
fixture stores (bot wall, Yandex blocked only on product pages), the HTTP API (SSRF, validation, rate limit), the agent
with a scripted model (prompt injection, off-site tools, budget) and the frontend (JS syntax, en/es/ru keys match).

GitHub Actions runs them on every push and pull request ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)).
Render deploys `main` only after CI passes (`autoDeployTrigger: checksPass` in `render.yaml`).

## Deploy
Render → New → Blueprint → this repository → Apply (config in `render.yaml`).
Reports are stored in a free Neon Postgres database (`DATABASE_URL`), so shared links survive restarts and deploys.

## Prototype limitations and next steps
- Only one product page is checked, not the whole catalog.
- No real run of shopper questions through ChatGPT/Claude/Perplexity ("are you mentioned in answers?") — the next step.
- No monitoring over time or alerts when something breaks.

## Built with AI
This prototype was built with Claude (Opus 5.5) in agentic mode.
- Initial prompt and how tokens were saved — [PROMPT.md](PROMPT.md)
- Actual token usage log — [TOKENS.md](TOKENS.md)
