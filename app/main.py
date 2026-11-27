import json, os, sqlite3, time, uuid
from collections import defaultdict
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .audit import AuditError, run_audit

ROOT = Path(__file__).parent
DB = os.getenv("DB_PATH", str(ROOT.parent / "agentlens.db"))
app = FastAPI(title="AgentLens API", version="1.0")


def db():
    con = sqlite3.connect(DB)
    con.execute("CREATE TABLE IF NOT EXISTS audits(id TEXT PRIMARY KEY, url TEXT, score INT, created REAL, report TEXT)")
    return con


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
                             json={"model": os.getenv("LLM_MODEL", "llama-3.1-8b-instant"), "max_tokens": 700, "temperature": 0.2, "response_format": {"type": "json_object"},
                                   "messages": [{"role": "user", "content": prompt}]})
            ans = json.loads(r.json()["choices"][0]["message"]["content"])
            return {"ru": ans["ru"], "en": ans["en"], "es": ans.get("es", ans["en"])}
    except Exception:
        return None


@app.post("/api/audit")
async def create_audit(body: AuditIn, request: Request):
    rate_limit(request.headers.get("x-forwarded-for", request.client.host).split(",")[0])
    try:
        report = await run_audit(body.url)
    except AuditError as e:
        raise HTTPException(400, e.msg)
    report["agent_answer"] = await llm_answer(report)
    rid = uuid.uuid4().hex[:10]
    report["id"] = rid
    with db() as con:
        con.execute("INSERT INTO audits VALUES(?,?,?,?,?)", (rid, report["url"], report["score"], time.time(), json.dumps(report, ensure_ascii=False)))
    return report


@app.get("/api/audit/{rid}")
def get_audit(rid: str):
    with db() as con:
        row = con.execute("SELECT report FROM audits WHERE id=?", (rid,)).fetchone()
    if not row:
        raise HTTPException(404, "Отчёт не найден")
    return json.loads(row[0])


@app.get("/api/recent")
def recent():
    with db() as con:
        rows = con.execute("SELECT id,url,score,created FROM audits ORDER BY created DESC LIMIT 8").fetchall()
    return [{"id": r[0], "url": r[1], "score": r[2], "created": r[3]} for r in rows]


@app.get("/healthz")
def health():
    return {"ok": True}


@app.get("/")
@app.get("/r/{rid}")
def index(rid: str | None = None):
    return FileResponse(ROOT / "static" / "index.html")
