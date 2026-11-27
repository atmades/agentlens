"""Аудит: как ИИ-агенты (ChatGPT, Claude, Perplexity, Gemini) видят интернет-магазин."""
import asyncio, ipaddress, json, os, re, socket, time
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

AI_BOTS = {
    "GPTBot": "OpenAI (обучение)",
    "OAI-SearchBot": "ChatGPT Search",
    "ChatGPT-User": "ChatGPT (действия пользователя)",
    "ClaudeBot": "Anthropic (обучение)",
    "Claude-SearchBot": "Claude Search",
    "Claude-User": "Claude (действия пользователя)",
    "PerplexityBot": "Perplexity",
    "Google-Extended": "Gemini",
    "Applebot-Extended": "Apple Intelligence",
    "CCBot": "Common Crawl",
}
PRODUCT_HINTS = re.compile(r"(/(products?|productos?|produtos?|item)/[^/?#]+|/p/[A-Z]{2,4}\d{5,}|-_JM$)", re.I)
SKIP_PRODUCT = re.compile(r"gift|regalo|card", re.I)
BOT_WALL = re.compile(r"captcha|just a moment|cf-chl|access denied|attention required|are you a robot|px-captcha|enable javascript and cookies", re.I)
UA = "AgentLensAudit/1.0 (+https://github.com/atmades/agentlens)"
ALLOW_PRIVATE = os.getenv("ALLOW_PRIVATE") == "1"


class AuditError(Exception):
    pass


def normalize_url(raw: str) -> str:
    raw = raw.strip()
    if not re.match(r"^https?://", raw, re.I):
        raw = "https://" + raw
    p = urlparse(raw)
    if not p.hostname:
        raise AuditError("Некорректный адрес")
    return f"{p.scheme}://{p.netloc}"


def guard_ssrf(host: str):
    """Не даём ходить во внутреннюю сеть сервера."""
    if ALLOW_PRIVATE:
        return
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        raise AuditError("Домен не найден")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise AuditError("Внутренние адреса запрещены")


def jsonld_items(soup: BeautifulSoup) -> list[dict]:
    out = []
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except (json.JSONDecodeError, TypeError):
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            d = stack.pop()
            if isinstance(d, list):
                stack.extend(d)
            elif isinstance(d, dict):
                out.append(d)
                if "@graph" in d:
                    stack.extend(d["@graph"] if isinstance(d["@graph"], list) else [d["@graph"]])
    return out


def has_type(item: dict, name: str) -> bool:
    t = item.get("@type")
    return name in (t if isinstance(t, list) else [t])


def check(cid, title, ok, weight, detail, fix=None, status=None):
    return {"id": cid, "title": title, "status": status or ("pass" if ok else "fail"),
            "weight": weight, "detail": detail, "fix": None if ok else fix}


async def fetch(client, url):
    try:
        r = await client.get(url)
        return r
    except httpx.HTTPError:
        return None


def is_product(u: str, base: str) -> bool:
    p = urlparse(u)
    return p.netloc == urlparse(base).netloc and bool(PRODUCT_HINTS.search(p.path)) and not SKIP_PRODUCT.search(p.path)


def product_from_sitemap(xml: str, base: str) -> list[str]:
    return [loc for loc in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml) if is_product(loc, base)][:3]


def product_from_links(soup: BeautifulSoup, base: str) -> list[str]:
    urls = dict.fromkeys(urljoin(base, a["href"]).split("?")[0] for a in soup.find_all("a", href=True))
    return [u for u in urls if is_product(u, base)][:3]


def audit_product(soup: BeautifulSoup, url: str) -> tuple[list, dict | None]:
    items = jsonld_items(soup)
    prods = [i for i in items if has_type(i, "Product")]
    for g in (i for i in items if has_type(i, "ProductGroup")):  # Shopify: товар = ProductGroup + варианты
        v = g.get("hasVariant") or [{}]
        v = v[0] if isinstance(v, list) else v
        prods.insert(0, {**v, **{k: val for k, val in g.items() if val and k != "hasVariant"}, "offers": v.get("offers") or g.get("offers")})
    if not prods:
        return [check("product_schema", "Разметка Product (schema.org)", False, 20,
                      f"На странице товара {url} нет JSON-LD Product — агент не поймёт цену и наличие.",
                      "Добавьте JSON-LD Product с name, image, description, brand, sku/gtin и offers (price, priceCurrency, availability).")], None
    p = prods[0]
    offers = p.get("offers") or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    if isinstance(offers, dict) and has_type(offers, "AggregateOffer") and "price" not in offers:
        offers = {**offers, "price": offers.get("lowPrice")}
    fields = {
        "name": bool(p.get("name")), "image": bool(p.get("image")),
        "description": bool(p.get("description")), "brand": bool(p.get("brand")),
        "sku/gtin": any(p.get(k) for k in ("sku", "gtin", "gtin13", "gtin12", "gtin8", "mpn")),
        "offers.price": bool(offers.get("price")), "offers.priceCurrency": bool(offers.get("priceCurrency")),
        "offers.availability": bool(offers.get("availability")),
        "aggregateRating": bool(p.get("aggregateRating")),
    }
    missing = [k for k, v in fields.items() if not v]
    crit = [k for k in ("name", "offers.price", "offers.priceCurrency", "offers.availability") if k in missing]
    status = "pass" if not missing else ("fail" if crit else "warn")
    res = [check("product_schema", "Разметка Product (schema.org)", status == "pass", 20,
                 f"Найден Product «{str(p.get('name',''))[:60]}». " + (f"Нет полей: {', '.join(missing)}." if missing else "Все ключевые поля на месте."),
                 f"Заполните в JSON-LD: {', '.join(missing)}. Без цены/наличия агенты не порекомендуют товар.", status)]
    summary = {k: p.get(k) for k in ("name", "brand", "sku")}
    summary["price"] = offers.get("price"); summary["currency"] = offers.get("priceCurrency")
    summary["availability"] = str(offers.get("availability", "")).split("/")[-1] or None
    summary["url"] = url
    if isinstance(summary["brand"], dict):
        summary["brand"] = summary["brand"].get("name")
    return res, summary


async def run_audit(raw_url: str) -> dict:
    base = normalize_url(raw_url)
    guard_ssrf(urlparse(base).hostname)
    t0 = time.monotonic()
    async def ssrf_hook(request):  # проверяем и каждый редирект
        guard_ssrf(request.url.host)

    async with httpx.AsyncClient(timeout=12, follow_redirects=True, headers={"User-Agent": UA}, max_redirects=5,
                                 event_hooks={"request": [ssrf_hook]}) as client:
        home, robots, llms, sitemap = await asyncio.gather(
            fetch(client, base + "/"), fetch(client, base + "/robots.txt"),
            fetch(client, base + "/llms.txt"), fetch(client, base + "/sitemap.xml"))
        if home is None or (home.status_code >= 400 and home.status_code not in (401, 403, 429, 503)):
            raise AuditError(f"Сайт не открылся ({home.status_code if home else 'нет ответа'})")
        load_ms = int((time.monotonic() - t0) * 1000)
        checks = []

        # 1. robots.txt для ИИ-ботов
        bots = {}
        robots_txt = robots.text if robots is not None and robots.status_code == 200 else ""
        rp = RobotFileParser(); rp.parse(robots_txt.splitlines())
        for bot, label in AI_BOTS.items():
            bots[bot] = {"label": label, "allowed": rp.can_fetch(bot, base + "/")}
        blocked = [b for b, v in bots.items() if not v["allowed"]]
        search_blocked = [b for b in blocked if b in ("OAI-SearchBot", "ChatGPT-User", "Claude-SearchBot", "Claude-User", "PerplexityBot")]
        checks.append(check("robots", "Доступ ИИ-ботов (robots.txt)", not search_blocked, 20,
                            "Все поисковые/агентные боты допущены." if not blocked else f"Заблокированы: {', '.join(blocked)}.",
                            f"Разрешите в robots.txt хотя бы поисковых ботов ({', '.join(search_blocked)}) — иначе магазин не попадёт в ответы ChatGPT/Claude/Perplexity.",
                            "pass" if not blocked else ("fail" if search_blocked else "warn")))

        # 2. llms.txt
        has_llms = llms is not None and llms.status_code == 200 and len(llms.text.strip()) > 20 and "<html" not in llms.text[:500].lower()
        checks.append(check("llms_txt", "Файл llms.txt", has_llms, 5,
                            "Найден /llms.txt." if has_llms else "Нет /llms.txt — краткой карты сайта для LLM.",
                            "Создайте /llms.txt: описание магазина, категории, ссылки на доставку/возврат/контакты (формат llmstxt.org).",
                            None if has_llms else "warn"))

        # 3. sitemap
        sm_text = sitemap.text if sitemap is not None and sitemap.status_code == 200 and "<loc>" in sitemap.text else ""
        if not sm_text:
            m = re.search(r"(?im)^sitemap:\s*(\S+)", robots_txt)
            if m:
                r = await fetch(client, m.group(1))
                sm_text = r.text if r is not None and r.status_code == 200 else ""
        if sm_text and "<sitemapindex" in sm_text:
            child = re.findall(r"<loc>\s*([^<\s]+)", sm_text)
            prod_child = next((c for c in child if "product" in c.lower()), child[0] if child else None)
            if prod_child:
                r = await fetch(client, prod_child)
                if r is not None and r.status_code == 200:
                    sm_text = r.text
        checks.append(check("sitemap", "Карта сайта (sitemap.xml)", bool(sm_text), 10,
                            "Sitemap найден." if sm_text else "Sitemap не найден ни в /sitemap.xml, ни в robots.txt.",
                            "Опубликуйте sitemap.xml и укажите его в robots.txt строкой «Sitemap: …»."))

        # 4. Главная: контент без JavaScript
        soup = BeautifulSoup(home.text, "html.parser")
        textsoup = BeautifulSoup(home.text, "html.parser")
        for s in textsoup(["script", "style", "noscript", "template"]):
            s.decompose()
        text_len = len(textsoup.get_text(" ", strip=True))
        walled = home.status_code in (401, 403, 429, 503) or (text_len < 300 and bool(BOT_WALL.search(home.text)))
        checks.append(check("bot_wall", "Антибот-защита пропускает агентов", not walled, 20,
                            "Главная отдаётся обычному боту без капчи." if not walled else "Сайт показывает боту капчу/заглушку вместо страницы — ИИ-агенты увидят то же самое.",
                            "Добавьте в исключения WAF/Cloudflare верифицированных ИИ-ботов (OAI-SearchBot, ChatGPT-User, Claude-User, PerplexityBot)."))
        checks.append(check("ssr", "Контент виден без JavaScript", text_len > 500, 15,
                            f"В HTML без выполнения JS ~{text_len} символов текста.",
                            "Большинство ИИ-краулеров не исполняют JS. Включите серверный рендеринг (SSR) или пререндер каталога.",
                            "pass" if text_len > 500 else ("warn" if text_len > 150 else "fail")))

        # 5. Мета-данные главной
        title = (soup.title.string or "").strip() if soup.title else ""
        desc = soup.find("meta", attrs={"name": "description"})
        og = soup.find("meta", property="og:title")
        lang = (soup.html or {}).get("lang") if soup.html else None
        miss = [n for n, v in (("title", title), ("meta description", desc and desc.get("content")), ("og:title", og), ("lang", lang)) if not v]
        checks.append(check("meta", "Мета-данные главной", not miss, 10,
                            "title, description, Open Graph и lang на месте." if not miss else f"Не хватает: {', '.join(miss)}.",
                            f"Добавьте: {', '.join(miss)}.", None if not miss else "warn"))

        # 6. Организация / магазин
        items = jsonld_items(soup)
        org = any(has_type(i, t) for i in items for t in ("Organization", "OnlineStore", "Store", "LocalBusiness", "WebSite"))
        checks.append(check("org_schema", "Разметка Organization / WebSite", org, 10,
                            "Найдена разметка бренда." if org else "Нет JSON-LD Organization/WebSite — агенту сложнее связать сайт с брендом.",
                            "Добавьте JSON-LD Organization (name, logo, url, sameAs: соцсети) и WebSite с SearchAction."))

        # 7. Страница товара
        # пробуем до 3 карточек: берём первую, где есть разметка Product
        candidates = list(dict.fromkeys((product_from_sitemap(sm_text, base) if sm_text else []) + product_from_links(soup, base)))[:3]
        product, pc = None, None
        for prod_url in candidates:
            pr = await fetch(client, prod_url)
            if pr is None or pr.status_code != 200:
                continue
            pc, product = audit_product(BeautifulSoup(pr.text, "html.parser"), prod_url)
            if product:
                break
        if pc:
            checks += pc
        else:
            checks.append(check("product_schema", "Разметка Product (schema.org)", False, 20,
                                "Не нашли доступной карточки товара по sitemap и ссылкам главной.",
                                "Сделайте карточки товаров доступными по прямым ссылкам и добавьте их в sitemap.", "warn"))

        # 8. Политики (доставка / возврат) — агенты отвечают на эти вопросы
        policy = re.search(r"(shipping|delivery|return|refund|env[ií]o|devoluci|доставк|возврат)", " ".join(a.get("href", "") + " " + a.get_text() for a in soup.find_all("a")), re.I)
        checks.append(check("policies", "Ссылки на доставку и возврат", bool(policy), 10,
                            "Есть ссылки на условия доставки/возврата." if policy else "Агент не находит условия доставки и возврата с главной.",
                            "Добавьте в футер ссылки на страницы доставки и возврата (лучше с разметкой MerchantReturnPolicy/OfferShippingDetails)."))

    score_map = {"pass": 1, "warn": 0.5, "fail": 0}
    total = sum(c["weight"] for c in checks)
    score = round(100 * sum(c["weight"] * score_map[c["status"]] for c in checks) / total)
    fixes = sorted([c for c in checks if c["fix"]], key=lambda c: (c["status"] != "fail", -c["weight"]))
    return {"url": base, "score": score, "grade": grade(score), "load_ms": load_ms, "checks": checks,
            "bots": bots, "product": product, "top_fixes": [{"title": c["title"], "fix": c["fix"]} for c in fixes[:5]]}


def grade(score: int) -> str:
    return "A" if score >= 85 else "B" if score >= 70 else "C" if score >= 50 else "D"
