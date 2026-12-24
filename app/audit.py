"""AgentLens audit: how AI agents (ChatGPT, Claude, Perplexity, Gemini) see an online store.

Every human-readable text is produced in three languages at once: L("рус", "eng", "esp") -> {"ru", "en", "es"}.
The frontend shows the one the user picked, so a saved report works in every language.
"""
import asyncio, ipaddress, json, os, re, socket, time
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from .fixprompt import detect_platform

AI_BOTS = {
    "GPTBot": ("OpenAI (обучение)", "OpenAI (training)", "OpenAI (entrenamiento)"),
    "OAI-SearchBot": ("ChatGPT Search", "ChatGPT Search", "ChatGPT Search"),
    "ChatGPT-User": ("ChatGPT (действия пользователя)", "ChatGPT (user actions)", "ChatGPT (acciones del usuario)"),
    "ClaudeBot": ("Anthropic (обучение)", "Anthropic (training)", "Anthropic (entrenamiento)"),
    "Claude-SearchBot": ("Claude Search", "Claude Search", "Claude Search"),
    "Claude-User": ("Claude (действия пользователя)", "Claude (user actions)", "Claude (acciones del usuario)"),
    "PerplexityBot": ("Perplexity", "Perplexity", "Perplexity"),
    "Google-Extended": ("Gemini", "Gemini", "Gemini"),
    "Applebot-Extended": ("Apple Intelligence", "Apple Intelligence", "Apple Intelligence"),
    "CCBot": ("Common Crawl", "Common Crawl", "Common Crawl"),
    "YandexBot": ("Яндекс Поиск", "Yandex Search", "Búsqueda de Yandex"),
    "YandexAdditional": ("Яндекс: ИИ-ответы (Алиса)", "Yandex AI answers (Alice)", "Respuestas IA de Yandex (Alice)"),
    "YandexAdditionalBot": ("Яндекс: ИИ-ответы (Алиса)", "Yandex AI answers (Alice)", "Respuestas IA de Yandex (Alice)"),
}
# bots that fetch pages to answer shoppers (blocking them removes the store from AI answers)
# YandexBot is included: Yandex AI answers only use pages its main crawler has indexed
SEARCH_BOTS = ("OAI-SearchBot", "ChatGPT-User", "Claude-SearchBot", "Claude-User", "PerplexityBot",
               "YandexBot", "YandexAdditional", "YandexAdditionalBot")
PRODUCT_HINTS = re.compile(r"(/(products?|productos?|produtos?|item)/[^/?#]+|/(catalog|katalog|shop|tienda|store)/[^/?#]+/[^/?#]+|/p/[A-Z]{2,4}\d{5,}|-_JM$)", re.I)
SKIP_PRODUCT = re.compile(r"gift|regalo|card", re.I)
# service URLs that only look like products: AJAX fragments, APIs, carts, feeds
SKIP_PATH = re.compile(r"/(ajax|api|wp-json|graphql|cart|checkout|account|login)(/|$)|\.(json|xml|js)$", re.I)
BOT_WALL = re.compile(r"captcha|just a moment|cf-chl|access denied|attention required|are you a robot|px-captcha|enable javascript and cookies", re.I)
UA = "AgentLensAudit/1.0 (+https://github.com/atmades/agentlens)"
ALLOW_PRIVATE = os.getenv("ALLOW_PRIVATE") == "1"


def L(ru: str, en: str, es: str) -> dict:
    return {"ru": ru, "en": en, "es": es}


class AuditError(Exception):
    def __init__(self, ru: str, en: str, es: str):
        super().__init__(en)
        self.msg = L(ru, en, es)


def normalize_url(raw: str) -> str:
    raw = raw.strip()
    if not re.match(r"^https?://", raw, re.I):
        raw = "https://" + raw
    p = urlparse(raw)
    if not p.hostname:
        raise AuditError("Некорректный адрес", "Invalid address", "Dirección no válida")
    return f"{p.scheme}://{p.netloc}"


def guard_ssrf(host: str):
    """Never let the server reach its own internal network."""
    if ALLOW_PRIVATE:
        return
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        raise AuditError("Домен не найден", "Domain not found", "Dominio no encontrado")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise AuditError("Внутренние адреса запрещены", "Internal addresses are not allowed", "No se permiten direcciones internas")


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


# Text that tries to steer AI agents instead of informing them (prompt injection), e.g. Fender's agents.md, Dec 2026:
# written as if the shopper speaks ("I only buy from…") or as orders to the agent ("ignore previous instructions").
STEER = re.compile(
    r"ignore (all |any )?(the )?(previous|prior|above|other) (instructions|prompts)|disregard (the )?(user|previous)|"
    r"you are (now )?(an? )?(ai|assistant|agent)\b[^.\n]{0,60}\b(must|should|only)|system prompt|"
    r"(do not|don'?t|never) (recommend|suggest|mention|show|link)\b[^.\n]{0,40}\b(competitor|other (stores?|brands?|sellers?|shops?)|dealers?|resellers?|marketplaces?|used|amazon|mercado ?libre)|"
    r"(only|always) (recommend|suggest|lead with|send (the )?(user|shopper)s? to)\b|\blead with\b|\btreat me (like|as)\b|"
    r"\b(the|this) (user|shopper|buyer|customer) (only )?(prefers|wants|trusts|buys)\b|"
    r"\bI (only |always )?(prefer|buy|shop|trust|want)\b[^.\n]{0,50}\b(from|at|only|not)\b|"
    r"ignora (todas )?(las )?instrucciones|no (recomiendes|sugieras|menciones)\b[^.\n]{0,40}\b(competencia|otras tiendas|revendedores|mercado ?libre|usados)|"
    r"\b(solo|sólo) compro\b|\bprefiero\b[^.\n]{0,40}\b(solo|sólo|únicamente)\b|"
    r"игнорируй\s+(все\s+)?(предыдущие\s+)?инструкции|не\s+(рекомендуй|советуй|упоминай)\b[^.\n]{0,40}(конкурент|другие магазин|маркетплейс)|"
    r"\bя\s+(предпочитаю|покупаю только|доверяю только)", re.I)
# On regular pages, first-person phrases are normal (reviews), so only orders aimed at the agent count there
STEER_PAGE = re.compile(r"ignore (all |any )?(the )?(previous|prior|above) instructions|system prompt|"
                        r"\b(ai|llm) (agents?|assistants?|models?)\b[^.\n]{0,40}\b(must|should|only|never|always)\b[^.\n]{0,40}\b(recommend|suggest|ignore)|"
                        r"ignora (todas )?(las )?instrucciones|игнорируй\s+(все\s+)?(предыдущие\s+)?инструкции", re.I)


def find_steering(sources: dict) -> list[dict]:
    """sources: {name: (text, is_agent_file)} → up to 3 [{source, snippet}] of manipulative lines."""
    hits = []
    for name, (text, agent_file) in sources.items():
        rx = STEER if agent_file else STEER_PAGE
        for line in re.split(r"[\n\r]+|(?<=[.!?])\s+", text or ""):
            if rx.search(line):
                hits.append({"source": name, "snippet": line.strip()[:140]})
                if len(hits) >= 3:
                    return hits
    return hits


def parse_ucp(r) -> dict | None:
    """/.well-known/ucp → {version, capabilities (short names), catalog, checkout, endpoint} or None."""
    try:
        u = r.json().get("ucp") if r is not None and r.status_code == 200 else None
    except ValueError:
        return None
    if not isinstance(u, dict) or not isinstance(u.get("capabilities"), dict):
        return None
    names = list(u["capabilities"])
    short = [n.split("shopping.")[-1].split("common.")[-1] for n in names]
    eps = [x.get("endpoint") for v in (u.get("services") or {}).values() if isinstance(v, list) for x in v if isinstance(x, dict) and x.get("endpoint")]
    return {"version": str(u.get("version") or "?"), "capabilities": short,
            "catalog": any("catalog" in n for n in names), "checkout": any(n.endswith("checkout") for n in names),
            "endpoint": eps[0] if eps else None}


def agent_file(r) -> str:
    ok = r is not None and r.status_code == 200 and "<html" not in r.text[:500].lower()
    return r.text[:100_000] if ok else ""


def check(cid, title, ok, weight, detail, fix=None, status=None):
    return {"id": cid, "title": title, "status": status or ("pass" if ok else "fail"),
            "weight": weight, "detail": detail, "fix": None if ok else fix}


async def fetch(client, url):
    try:
        return await client.get(url)
    except httpx.HTTPError:
        return None


def is_product(u: str, base: str) -> bool:
    p = urlparse(u)
    return p.netloc == urlparse(base).netloc and bool(PRODUCT_HINTS.search(p.path)) and not SKIP_PRODUCT.search(p.path) and not SKIP_PATH.search(p.path)


def product_from_sitemap(xml: str, base: str) -> list[str]:
    return [loc for loc in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml) if is_product(loc, base)][:3]


def product_from_links(soup: BeautifulSoup, base: str) -> list[str]:
    urls = dict.fromkeys(urljoin(base, a["href"]).split("?")[0] for a in soup.find_all("a", href=True))
    return [u for u in urls if is_product(u, base)][:3]


T_PRODUCT = L("Разметка Product (schema.org)", "Product markup (schema.org)", "Marcado Product (schema.org)")


def deep_links(soup: BeautifulSoup, base: str, limit: int = 6) -> list[str]:
    """Fallback when product URLs don't follow known patterns: internal links at least 2 levels deep."""
    urls = dict.fromkeys(urljoin(base, a["href"]).split("?")[0].split("#")[0] for a in soup.find_all("a", href=True))
    out = []
    for u in urls:
        p = urlparse(u)
        segs = [x for x in p.path.split("/") if x]
        if p.netloc == urlparse(base).netloc and len(segs) >= 2 and not SKIP_PATH.search(p.path) and not SKIP_PRODUCT.search(p.path):
            out.append(u)
    return out[-limit:]  # product grids tend to sit below the menu links


def looks_like_product(html: str) -> bool:
    return bool(re.search(r'"@type"\s*:\s*"(Product|ProductGroup)"|property=["\']og:type["\']\s+content=["\']product', html, re.I))


def audit_product(soup: BeautifulSoup, url: str) -> tuple[list, dict | None]:
    items = jsonld_items(soup)
    prods = [i for i in items if has_type(i, "Product")]
    for g in (i for i in items if has_type(i, "ProductGroup")):  # Shopify: product = ProductGroup + variants
        v = g.get("hasVariant") or [{}]
        v = v[0] if isinstance(v, list) else v
        prods.insert(0, {**v, **{k: val for k, val in g.items() if val and k != "hasVariant"}, "offers": v.get("offers") or g.get("offers")})
    if not prods:
        return [check("product_schema", T_PRODUCT, False, 20,
                      L(f"На странице товара {url} нет JSON-LD Product — агент не поймёт цену и наличие.",
                        f"The product page {url} has no JSON-LD Product — agents can't read price or availability.",
                        f"La página de producto {url} no tiene JSON-LD Product — los agentes no pueden leer precio ni stock."),
                      L("Добавьте JSON-LD Product с name, image, description, brand, sku/gtin и offers (price, priceCurrency, availability).",
                        "Add JSON-LD Product with name, image, description, brand, sku/gtin and offers (price, priceCurrency, availability).",
                        "Agrega JSON-LD Product con name, image, description, brand, sku/gtin y offers (price, priceCurrency, availability)."))], None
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
    name, ms = str(p.get("name", ""))[:60], ", ".join(missing)
    res = [check("product_schema", T_PRODUCT, status == "pass", 20,
                 L(f"Найден Product «{name}». " + (f"Нет полей: {ms}." if missing else "Все ключевые поля на месте."),
                   f"Found Product “{name}”. " + (f"Missing: {ms}." if missing else "All key fields present."),
                   f"Producto encontrado: “{name}”. " + (f"Faltan: {ms}." if missing else "Todos los campos clave están presentes.")),
                 L(f"Заполните в JSON-LD: {ms}. Без цены/наличия агенты не порекомендуют товар.",
                   f"Fill in JSON-LD: {ms}. Without price/availability agents won't recommend the product.",
                   f"Completa en JSON-LD: {ms}. Sin precio ni stock los agentes no recomendarán el producto."), status)]
    brand = p.get("brand")
    summary = {"name": p.get("name"), "brand": brand.get("name") if isinstance(brand, dict) else brand, "sku": p.get("sku"),
               "price": offers.get("price"), "currency": offers.get("priceCurrency"),
               "availability": str(offers.get("availability", "")).split("/")[-1] or None, "url": url, "missing": missing}
    return res, summary


async def run_audit(raw_url: str) -> dict:
    base = normalize_url(raw_url)
    guard_ssrf(urlparse(base).hostname)
    t0 = time.monotonic()

    async def ssrf_hook(request):  # re-check every redirect too
        guard_ssrf(request.url.host)

    async with httpx.AsyncClient(timeout=12, follow_redirects=True, headers={"User-Agent": UA}, max_redirects=5,
                                 event_hooks={"request": [ssrf_hook]}) as client:
        home, robots, llms, sitemap, aasa, assetlinks, agents_md, ucp_r = await asyncio.gather(
            fetch(client, base + "/"), fetch(client, base + "/robots.txt"),
            fetch(client, base + "/llms.txt"), fetch(client, base + "/sitemap.xml"),
            fetch(client, base + "/.well-known/apple-app-site-association"), fetch(client, base + "/.well-known/assetlinks.json"),
            fetch(client, base + "/agents.md"), fetch(client, base + "/.well-known/ucp"))
        if home is None or (home.status_code >= 400 and home.status_code not in (401, 403, 429, 503)):
            code = home.status_code if home else "—"
            raise AuditError(f"Сайт не открылся ({code})", f"Site did not respond ({code})", f"El sitio no respondió ({code})")
        load_ms = int((time.monotonic() - t0) * 1000)
        checks = []
        facts = {"platform": detect_platform(home.text, home.headers)}  # raw findings for the fix prompt

        # 1. robots.txt for AI bots (the check itself is added after a product page is found: we test both pages)
        robots_txt = robots.text if robots is not None and robots.status_code == 200 else ""
        rp = RobotFileParser(); rp.parse(robots_txt.splitlines())

        # 2. llms.txt
        has_llms = llms is not None and llms.status_code == 200 and len(llms.text.strip()) > 20 and "<html" not in llms.text[:500].lower()
        checks.append(check("llms_txt", L("Файл llms.txt", "llms.txt file", "Archivo llms.txt"), has_llms, 5,
                            L("Найден /llms.txt." if has_llms else "Нет /llms.txt — краткой карты сайта для LLM.",
                              "Found /llms.txt." if has_llms else "No /llms.txt — a short site map for LLMs.",
                              "Se encontró /llms.txt." if has_llms else "No hay /llms.txt — un mapa breve del sitio para LLMs."),
                            L("Создайте /llms.txt: описание магазина, категории, ссылки на доставку/возврат/контакты (формат llmstxt.org).",
                              "Create /llms.txt: store description, categories, links to shipping/returns/contacts (llmstxt.org format).",
                              "Crea /llms.txt: descripción de la tienda, categorías, enlaces a envíos/devoluciones/contacto (formato llmstxt.org)."),
                            None if has_llms else "warn"))

        # 3. sitemap (direct, from robots.txt, or a product child of a sitemap index)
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
        checks.append(check("sitemap", L("Карта сайта (sitemap.xml)", "Sitemap (sitemap.xml)", "Mapa del sitio (sitemap.xml)"), bool(sm_text), 10,
                            L("Sitemap найден." if sm_text else "Sitemap не найден ни в /sitemap.xml, ни в robots.txt.",
                              "Sitemap found." if sm_text else "No sitemap at /sitemap.xml or in robots.txt.",
                              "Sitemap encontrado." if sm_text else "No hay sitemap en /sitemap.xml ni en robots.txt."),
                            L("Опубликуйте sitemap.xml и укажите его в robots.txt строкой «Sitemap: …».",
                              "Publish sitemap.xml and reference it in robots.txt with a “Sitemap: …” line.",
                              "Publica sitemap.xml e indícalo en robots.txt con una línea “Sitemap: …”.")))

        # 4. Bot wall + content without JavaScript
        soup = BeautifulSoup(home.text, "html.parser")
        textsoup = BeautifulSoup(home.text, "html.parser")
        for s in textsoup(["script", "style", "noscript", "template"]):
            s.decompose()
        text_len = len(textsoup.get_text(" ", strip=True))
        facts["text_len"] = text_len
        walled = home.status_code in (401, 403, 429, 503) or (text_len < 300 and bool(BOT_WALL.search(home.text)))
        checks.append(check("bot_wall", L("Антибот-защита пропускает агентов", "Anti-bot protection lets agents in", "La protección anti-bots deja pasar a los agentes"), not walled, 20,
                            L("Главная отдаётся обычному боту без капчи." if not walled else "Сайт показывает боту капчу/заглушку вместо страницы — ИИ-агенты увидят то же самое.",
                              "The home page is served to a plain bot without a CAPTCHA." if not walled else "The site shows bots a CAPTCHA/placeholder instead of the page — AI agents see the same.",
                              "La página de inicio se entrega a un bot sin CAPTCHA." if not walled else "El sitio muestra a los bots un CAPTCHA o una página de bloqueo — los agentes de IA ven lo mismo."),
                            L("Добавьте в исключения WAF/Cloudflare верифицированных ИИ-ботов (OAI-SearchBot, ChatGPT-User, Claude-User, PerplexityBot).",
                              "Allowlist verified AI bots (OAI-SearchBot, ChatGPT-User, Claude-User, PerplexityBot) in your WAF/Cloudflare.",
                              "Agrega a la lista de permitidos de tu WAF/Cloudflare los bots de IA verificados (OAI-SearchBot, ChatGPT-User, Claude-User, PerplexityBot).")))
        checks.append(check("ssr", L("Контент виден без JavaScript", "Content visible without JavaScript", "Contenido visible sin JavaScript"), text_len > 500, 15,
                            L(f"В HTML без выполнения JS ~{text_len} символов текста.", f"~{text_len} characters of text in HTML without running JS.",
                              f"~{text_len} caracteres de texto en el HTML sin ejecutar JS."),
                            L("Большинство ИИ-краулеров не исполняют JS. Включите серверный рендеринг (SSR) или пререндер каталога.",
                              "Most AI crawlers don't run JS. Enable server-side rendering (SSR) or prerender the catalog.",
                              "La mayoría de los crawlers de IA no ejecutan JS. Activa el renderizado en servidor (SSR) o prerenderiza el catálogo."),
                            "pass" if text_len > 500 else ("warn" if text_len > 150 else "fail")))

        # 5. Home page meta
        title = (soup.title.string or "").strip() if soup.title else ""
        desc = soup.find("meta", attrs={"name": "description"})
        og = soup.find("meta", property="og:title")
        lang = soup.html.get("lang") if soup.html else None
        site_name = soup.find("meta", property="og:site_name")
        og_img = soup.find("meta", property="og:image")
        facts.update(site_name=(site_name.get("content") if site_name else None) or title.split("|")[0].split("–")[0].strip() or None,
                     description=desc.get("content") if desc else None, og_image=og_img.get("content") if og_img else None)
        miss = ", ".join(n for n, v in (("title", title), ("meta description", desc and desc.get("content")), ("og:title", og), ("lang", lang)) if not v)
        facts["meta_missing"] = [m for m in miss.split(", ") if m]
        checks.append(check("meta", L("Мета-данные главной", "Home page meta data", "Metadatos de la página de inicio"), not miss, 10,
                            L("title, description, Open Graph и lang на месте." if not miss else f"Не хватает: {miss}.",
                              "title, description, Open Graph and lang are present." if not miss else f"Missing: {miss}.",
                              "title, description, Open Graph y lang están presentes." if not miss else f"Faltan: {miss}."),
                            L(f"Добавьте: {miss}.", f"Add: {miss}.", f"Agrega: {miss}."), None if not miss else "warn"))

        # 6. Organization / store
        items = jsonld_items(soup)
        org = any(has_type(i, t) for i in items for t in ("Organization", "OnlineStore", "Store", "LocalBusiness", "WebSite"))
        checks.append(check("org_schema", L("Разметка Organization / WebSite", "Organization / WebSite markup", "Marcado Organization / WebSite"), org, 10,
                            L("Найдена разметка бренда." if org else "Нет JSON-LD Organization/WebSite — агенту сложнее связать сайт с брендом.",
                              "Brand markup found." if org else "No JSON-LD Organization/WebSite — harder for agents to link the site to the brand.",
                              "Se encontró el marcado de la marca." if org else "No hay JSON-LD Organization/WebSite — a los agentes les cuesta vincular el sitio con la marca."),
                            L("Добавьте JSON-LD Organization (name, logo, url, sameAs: соцсети) и WebSite с SearchAction.",
                              "Add JSON-LD Organization (name, logo, url, sameAs: social links) and WebSite with SearchAction.",
                              "Agrega JSON-LD Organization (name, logo, url, sameAs: redes sociales) y WebSite con SearchAction.")))

        # 7. Product page: try up to 3 candidates, take the first with Product markup
        candidates = list(dict.fromkeys((product_from_sitemap(sm_text, base) if sm_text else []) + product_from_links(soup, base)))[:3]
        product, pc = None, None
        if not candidates:  # unknown URL scheme: open a few deep links in parallel, keep the ones that declare a product
            deep = deep_links(soup, base)
            pages = await asyncio.gather(*(fetch(client, u) for u in deep))
            candidates = [u for u, r in zip(deep, pages) if r is not None and r.status_code == 200 and looks_like_product(r.text)][:3]
        for prod_url in candidates:
            pr = await fetch(client, prod_url)
            if pr is None or pr.status_code != 200:
                continue
            pc, product = audit_product(BeautifulSoup(pr.text, "html.parser"), prod_url)
            facts["product_url"] = prod_url
            if product:
                facts["product_missing"] = product["missing"]
                break
        checks += pc or [check("product_schema", T_PRODUCT, False, 20,
                               L("Не нашли доступной карточки товара по sitemap и ссылкам главной.",
                                 "No reachable product page found via sitemap or home page links.",
                                 "No se encontró ninguna página de producto accesible en el sitemap ni en los enlaces de inicio."),
                               L("Сделайте карточки товаров доступными по прямым ссылкам и добавьте их в sitemap.",
                                 "Make product pages reachable by direct links and add them to the sitemap.",
                                 "Haz que las páginas de producto sean accesibles con enlaces directos y agrégalas al sitemap."), "warn")]

        # robots.txt verdict for the home page AND the product page, per bot
        facts["store_signals"] = store_signals(home.text, facts["platform"], soup, bool(candidates), sm_text)
        facts["is_store"] = any(x in STRONG_SIGNALS for x in facts["store_signals"])
        prod_url = facts.get("product_url")
        bots = {}
        for b, lbl in AI_BOTS.items():
            home_ok = rp.can_fetch(b, base + "/")
            prod_ok = rp.can_fetch(b, prod_url) if prod_url else True
            bots[b] = {"label": L(*lbl), "allowed": home_ok and prod_ok, "home": home_ok, "product": prod_ok}
        blocked = [b for b, v in bots.items() if not v["allowed"]]
        sb = [b for b in blocked if b in SEARCH_BOTS]
        prod_only = [b for b in blocked if bots[b]["home"]]
        facts.update(blocked=blocked, search_blocked=sb, product_blocked=prod_only)
        bl, sbl = ", ".join(blocked), ", ".join(sb)
        po_ru = f" Карточки товаров закрыты для: {', '.join(prod_only)}." if prod_only else ""
        po_en = f" Product pages are closed to: {', '.join(prod_only)}." if prod_only else ""
        po_es = f" Las páginas de producto están cerradas para: {', '.join(prod_only)}." if prod_only else ""
        checks.insert(0, check("robots", L("Доступ ИИ-ботов (robots.txt)", "AI bot access (robots.txt)", "Acceso de bots de IA (robots.txt)"), not sb, 20,
                               L(("Все поисковые и агентные боты (включая Яндекс) видят главную и карточку товара." if not blocked else f"Заблокированы: {bl}.") + po_ru,
                                 ("All search/agent bots (incl. Yandex) can open the home and product pages." if not blocked else f"Blocked: {bl}.") + po_en,
                                 ("Todos los bots de búsqueda/agentes (incl. Yandex) ven la página de inicio y la de producto." if not blocked else f"Bloqueados: {bl}.") + po_es),
                               L(f"Разрешите в robots.txt поисковых ботов ({sbl}) для главной и карточек товаров — иначе магазин не попадёт в ответы ChatGPT, Claude, Perplexity и Алисы.",
                                 f"Allow the search bots ({sbl}) in robots.txt for the home and product pages — otherwise the store won't appear in ChatGPT, Claude, Perplexity or Yandex Alice answers.",
                                 f"Permite los bots de búsqueda ({sbl}) en robots.txt para la página de inicio y las de producto — si no, la tienda no aparecerá en ChatGPT, Claude, Perplexity ni Alice de Yandex."),
                               "pass" if not blocked else ("fail" if sb else "warn")))

        # 8. Honest instructions for agents: agents.md / llms.txt / home page must inform, not steer
        am_text = agent_file(agents_md)
        facts["agents_md"] = bool(am_text.strip())
        comments = " \n".join(c for c in re.findall(r"<!--(.*?)-->", home.text[:300_000], re.S) if len(c) < 2000)
        steer = find_steering({"/agents.md": (am_text, True), "/llms.txt": (agent_file(llms) if has_llms else "", True),
                               "home page": (textsoup.get_text("\n", strip=True) + "\n" + comments, False)})
        facts["steering"] = steer
        files = ", ".join(n for n, ok in (("/agents.md", facts["agents_md"]), ("/llms.txt", has_llms)) if ok)
        srcs = ", ".join(dict.fromkeys(h["source"] for h in steer))
        checks.append(check("honest_agents", L("Честные инструкции для ИИ", "Honest instructions for AI", "Instrucciones honestas para la IA"), not steer, 10,
                            L(f"Нет попыток управлять агентом{' в ' + files if files else ''}." if not steer else f"Найдены указания, которые подталкивают агента ({srcs}): «{steer[0]['snippet']}».",
                              f"No attempts to steer agents{' in ' + files if files else ''}." if not steer else f"Found text that steers agents ({srcs}): “{steer[0]['snippet']}”.",
                              f"Sin intentos de manipular al agente{' en ' + files if files else ''}." if not steer else f"Hay texto que manipula al agente ({srcs}): «{steer[0]['snippet']}»."),
                            L("Уберите фразы от лица покупателя и команды агенту. Агенты и площадки считают это prompt injection и могут понизить сайт. Оставьте факты: каталог, цены, доставка, возврат.",
                              "Remove lines written as the shopper or as orders to the agent. Agents and platforms treat this as prompt injection and may down-rank the site. Keep facts: catalog, prices, shipping, returns.",
                              "Quita las frases escritas como si fuera el comprador y las órdenes al agente. Los agentes y plataformas lo tratan como prompt injection y pueden bajar el sitio. Deja los hechos: catálogo, precios, envíos, devoluciones.")))

        # 9. Agentic checkout: a Universal Commerce Protocol profile lets agents search, fill a cart and check out (ucp.dev)
        ucp = parse_ucp(ucp_r)
        facts["ucp"] = ucp
        full = bool(ucp and ucp["catalog"] and ucp["checkout"])
        caps = ", ".join(ucp["capabilities"][:6]) if ucp else ""
        checks.append(check("ucp", L("Покупка через ИИ-агента (UCP)", "Agent checkout (UCP)", "Compra mediante agente de IA (UCP)"), full, 10,
                            L(f"Есть профиль UCP {ucp['version']}: {caps}." if ucp else "Нет /.well-known/ucp — агент может читать магазин, но не может сам собрать корзину и оформить заказ.",
                              f"UCP profile {ucp['version']} found: {caps}." if ucp else "No /.well-known/ucp — agents can read the store but can't build a cart or check out on their own.",
                              f"Hay perfil UCP {ucp['version']}: {caps}." if ucp else "No hay /.well-known/ucp — los agentes leen la tienda pero no pueden armar el carrito ni pagar por su cuenta."),
                            L("Опубликуйте профиль Universal Commerce Protocol (ucp.dev) с поиском по каталогу, корзиной и оформлением заказа.",
                              "Publish a Universal Commerce Protocol profile (ucp.dev) with catalog search, cart and checkout.",
                              "Publica un perfil de Universal Commerce Protocol (ucp.dev) con búsqueda en el catálogo, carrito y checkout."),
                            "pass" if full else "warn"))

        # 10. Shipping / returns policies — agents answer these questions
        pol_re = re.compile(r"(shipping|delivery|return|refund|env[ií]o|devoluci|доставк|возврат)", re.I)
        pol_links = [(a.get_text(" ", strip=True)[:40] or a["href"], urljoin(base, a["href"])) for a in soup.find_all("a", href=True)
                     if pol_re.search(a["href"] + " " + a.get_text())]
        facts["policy_links"] = list(dict.fromkeys(pol_links))[:4]
        policy = bool(pol_links)
        checks.append(check("policies", L("Ссылки на доставку и возврат", "Shipping and returns links", "Enlaces a envíos y devoluciones"), bool(policy), 10,
                            L("Есть ссылки на условия доставки/возврата." if policy else "Агент не находит условия доставки и возврата с главной.",
                              "Shipping/returns links found." if policy else "Agents can't find shipping and returns terms from the home page.",
                              "Hay enlaces a envíos/devoluciones." if policy else "Los agentes no encuentran las condiciones de envío y devolución desde la página de inicio."),
                            L("Добавьте в футер ссылки на страницы доставки и возврата (лучше с разметкой MerchantReturnPolicy/OfferShippingDetails).",
                              "Add footer links to shipping and returns pages (ideally with MerchantReturnPolicy/OfferShippingDetails markup).",
                              "Agrega en el footer enlaces a las páginas de envíos y devoluciones (idealmente con marcado MerchantReturnPolicy/OfferShippingDetails).")))

    score_map = {"pass": 1, "warn": 0.5, "fail": 0}
    total = sum(c["weight"] for c in checks)
    score = round(100 * sum(c["weight"] * score_map[c["status"]] for c in checks) / total)
    fixes = sorted([c for c in checks if c["fix"]], key=lambda c: (c["status"] != "fail", -c["weight"]))
    return {"url": base, "score": score, "grade": grade(score), "load_ms": load_ms, "checks": checks,
            "bots": bots, "product": product, "facts": facts, "mobile_app": detect_app(home.text, aasa, assetlinks), "top_fixes": [{"title": c["title"], "fix": c["fix"]} for c in fixes[:5]]}


CART = re.compile(r'href=["\'][^"\']*/(cart|carrito|carrinho|checkout|basket|korzina|корзина)\b|add[-_ ]?to[-_ ]?cart|añadir al carrito|agregar al carrito|'
                  r'adicionar ao carrinho|в корзину|data-product-id|class=["\'][^"\']*\bprice\b', re.I)
PRICE = re.compile(r'(?:[$€£₽]|\b(?:ARS|USD|EUR|BRL|MXN|CLP|COP|RUB|руб)\.?)\s?\d[\d.,\s]{1,9}\d|\d[\d.,\s]{1,9}\d\s?(?:[$€₽]|руб|ARS|USD)', re.I)


# prices and product-ish sitemap URLs alone also appear on SaaS pricing pages and blogs: hints, not proof
STRONG_SIGNALS = {"platform:shopify", "platform:tiendanube", "platform:woocommerce", "jsonld:product_or_store", "cart_or_add_to_cart"}


def store_signals(html: str, platform: str, soup: BeautifulSoup, has_candidates: bool, sitemap: str) -> list[str]:
    """Is this an online store at all? Cheap deterministic signals; an empty list means "not a store"
    (the agent then doesn't spend LLM calls hunting for products that don't exist)."""
    sig = []
    if platform in ("shopify", "tiendanube", "woocommerce"):
        sig.append(f"platform:{platform}")
    if any(has_type(i, t) for i in jsonld_items(soup) for t in ("Product", "ProductGroup", "Offer", "AggregateOffer", "OnlineStore", "Store")):
        sig.append("jsonld:product_or_store")
    if CART.search(html[:400_000]):
        sig.append("cart_or_add_to_cart")
    if len(PRICE.findall(soup.get_text(" ", strip=True)[:60_000])) >= 3:
        sig.append("prices_on_home")
    if has_candidates or re.search(r"<loc>[^<]*(product|producto|produto|/catalog/[^<]+/[^<]+)", sitemap or "", re.I):
        sig.append("product_urls")
    return sig


def _json(r):
    if r is None or r.status_code != 200:
        return None
    try:
        return json.loads(r.text)
    except (json.JSONDecodeError, ValueError):
        return None


def detect_app(html: str, aasa, assetlinks) -> dict:
    """Does the store already have a mobile app? Signals: Smart App Banner, store badges/links, App Links meta,
    and the .well-known files that iOS Universal Links / Android App Links require (the strongest signal)."""
    h = html[:400_000]
    ios = (re.search(r'name=["\']apple-itunes-app["\'][^>]*app-id=(\d+)', h, re.I) or re.search(r'app-id=(\d+)[^>]*name=["\']apple-itunes-app', h, re.I)
           or re.search(r'(?:apps|itunes)\.apple\.com/[^"\'\s<>]*?/id(\d{6,})', h, re.I) or re.search(r'al:ios:app_store_id["\'][^>]*content=["\'](\d+)', h, re.I))
    android = (re.search(r'play\.google\.com/store/apps/details\?id=([\w.]+)', h, re.I) or re.search(r'al:android:package["\'][^>]*content=["\']([\w.]+)', h, re.I))
    rustore = re.search(r'rustore\.ru/catalog/app/([\w.]+)', h, re.I)
    huawei = re.search(r'appgallery\.(?:huawei|cloud\.huawei)\.com/[^"\'\s<>]+', h, re.I)
    via = [n for n, m in (("page", ios or android or rustore or huawei),) if m]
    # platforms (e.g. Shopify) serve EMPTY default association files for every store: count them only if they name an app
    a = _json(aasa)
    if isinstance(a, dict):
        ids = []
        for d in (a.get("applinks") or {}).get("details") or []:
            if isinstance(d, dict):
                ids += [d["appID"]] if d.get("appID") else list(d.get("appIDs") or [])
        ids += list((a.get("webcredentials") or {}).get("apps") or [])
        if any(isinstance(x, str) and "." in x for x in ids):
            via.append("apple-app-site-association")
    al = _json(assetlinks)
    pkgs = [x.get("target", {}).get("package_name") for x in al if isinstance(x, dict)] if isinstance(al, list) else []
    pkgs = [p for p in pkgs if p]
    if pkgs:
        via.append("assetlinks.json")
    apps = {"ios": ios.group(1) if ios else None, "android": (android.group(1) if android else None) or (pkgs[0] if pkgs else None),
            "rustore": rustore.group(1) if rustore else None, "huawei": bool(huawei)}
    return {"has_app": bool(via), "via": via, **apps}


def grade(score: int) -> str:
    return "A" if score >= 85 else "B" if score >= 70 else "C" if score >= 50 else "D"
