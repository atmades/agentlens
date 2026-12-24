import json, os, time, uuid
from contextlib import asynccontextmanager
from collections import defaultdict
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel

from . import db
from . import agent, fixprompt
from .audit import AuditError, run_audit

ROOT = Path(__file__).parent
@asynccontextmanager
async def lifespan(_app):
    db.init()  # create the table if it does not exist yet
    yield


app = FastAPI(title="AgentLens API", version="1.0", lifespan=lifespan)


class AuditIn(BaseModel):
    url: str


_hits: dict[str, list[float]] = defaultdict(list)


def rate_limit(ip: str, limit=10, window=60):
    now = time.time()
    _hits[ip] = [t for t in _hits[ip] if now - t < window]
    if len(_hits[ip]) >= limit:
        raise HTTPException(429, {"ru": "Слишком много запросов, подождите минуту", "en": "Too many requests, please wait a minute", "es": "Demasiadas solicitudes, espera un minuto"})
    _hits[ip].append(now)


async def llm_answer(report: dict) -> dict | None:
    """Опционально: как ИИ-ассистент ответит покупателю по данным, которые он видит. Любой OpenAI-совместимый API."""
    key = os.getenv("LLM_API_KEY")
    if not key:
        return None
    seen = {"store": report["url"], "product": report["product"],
            "problems": [c["title"]["en"] + ": " + c["detail"]["en"] for c in report["checks"] if c["status"] != "pass"]}
    prompt = ("You are an AI shopping assistant. A shopper asks: 'Should I buy this product here, how much is it and is it in stock?'. "
              "Answer ONLY from the data below that you could extract from the site; if data is missing, say honestly what is missing. "
              "3-4 sentences. Return JSON {\"en\": \"answer in English\", \"es\": \"the same answer in Spanish\", \"ru\": \"the same answer in Russian\"} and nothing else.\n"
              + json.dumps(seen, ensure_ascii=False)[:3000])
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post(os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1") + "/chat/completions",
                             headers={"Authorization": f"Bearer {key}"},
                             json={"model": os.getenv("LLM_MODEL", "openai/gpt-oss-20b"), "max_tokens": 1500, "temperature": 0.2, "reasoning_effort": "low", "response_format": {"type": "json_object"},
                                   "messages": [{"role": "user", "content": prompt}]})
            ans = json.loads(r.json()["choices"][0]["message"]["content"])
            return {"ru": ans["ru"], "en": ans["en"], "es": ans.get("es", ans["en"])}
    except Exception:
        return None


@app.post("/api/audit")
async def create_audit(body: AuditIn, request: Request):
    return await _audit(body, request, use_agent=False)


@app.post("/api/agent-audit")
async def create_agent_audit(body: AuditIn, request: Request):
    """Baseline audit + agent investigation. Needs an LLM with tool calling (LLM_API_KEY)."""
    if not os.getenv("LLM_API_KEY"):
        raise HTTPException(501, {"ru": "Агент выключен: не задан LLM_API_KEY", "en": "Agent is off: LLM_API_KEY is not set", "es": "El agente está apagado: falta LLM_API_KEY"})
    return await _audit(body, request, use_agent=True)


async def _audit(body: AuditIn, request: Request, use_agent: bool):
    rate_limit(request.headers.get("x-forwarded-for", request.client.host).split(",")[0], limit=4 if use_agent else 10)
    try:
        report = await run_audit(body.url)
    except AuditError as e:
        raise HTTPException(400, e.msg)
    if use_agent:
        report = await agent.investigate(report)
    report["agent_answer"] = await llm_answer(report)
    rid = uuid.uuid4().hex[:10]
    report["id"] = rid
    base = os.getenv("PUBLIC_URL", str(request.base_url).rstrip("/").replace("http://", "https://"))
    report["fix_prompt"] = fixprompt.build(report, f"{base}/r/{rid}")
    db.save_report(rid, report)
    return report


@app.get("/api/audit/{rid}")
def get_audit(rid: str):
    report = db.get_report(rid)
    if not report:
        raise HTTPException(404, {"ru": "Отчёт не найден", "en": "Report not found", "es": "Informe no encontrado"})
    return report


@app.get("/api/recent")
def recent():
    return db.recent_reports()


@app.get("/healthz")
def health():
    return {"ok": True, "storage": "postgres" if db.USE_PG else "sqlite"}


@app.get("/skill/SKILL.md")
def skill():
    """Agent Skill for Claude Code / Codex: audit -> fix -> re-audit loop."""
    return FileResponse(ROOT.parent / "skill" / "agentlens-fix" / "SKILL.md", media_type="text/markdown; charset=utf-8")


# AgentLens passes its own audit: AI bots allowed, llms.txt published
@app.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    return "User-agent: *\nAllow: /\nDisallow: /api/\n\nSitemap: https://agentlens.maxim-nikitin.com/sitemap.xml\n"


@app.get("/sitemap.xml")
def sitemap():
    from fastapi import Response
    urls = "".join(f"<url><loc>https://agentlens.maxim-nikitin.com{u}</loc></url>" for u in ("/", "/llms.txt", "/skill/SKILL.md"))
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>', media_type="application/xml")


@app.get("/llms.txt", response_class=PlainTextResponse)
def llms():
    return ("# AgentLens\n\n> Audits an online store for AI shopping agents (ChatGPT, Claude, Perplexity, Gemini) and returns a score, "
            "a prioritized fix list and a ready-made fix prompt for the developer's AI coding agent.\n\n"
            "## Checks\n- AI bot access (robots.txt, 13 bots incl. Yandex), anti-bot walls, content without JavaScript\n"
            "- Product JSON-LD, sitemap, llms.txt, meta data, Organization markup, shipping/returns links\n"
            "- Honest instructions for AI: flags prompt injection in /agents.md, /llms.txt and the home page\n"
            "- Agent checkout: Universal Commerce Protocol profile at /.well-known/ucp\n\n"
            "## Use\n- [Run an audit](https://agentlens.maxim-nikitin.com/): enter a store URL\n"
            "- API: POST /api/audit with JSON {\"url\": \"store.com\"} -> report JSON (score, checks, facts, fix_prompt)\n"
            "- [Agent Skill for Claude Code / Codex](https://agentlens.maxim-nikitin.com/skill/SKILL.md): audit -> fix -> re-audit loop\n\n"
            "## Source\n- [GitHub](https://github.com/atmades/agentlens)\n")


@app.get("/")
@app.get("/r/{rid}")
def index(rid: str | None = None):
    return FileResponse(ROOT / "static" / "index.html")
