"""Turn an audit report into a ready-to-paste task for the developer's AI coding agent (Claude Code, Cursor, Codex).

No LLM involved: every failed check maps to a template with WHERE to change (platform-specific),
WHAT to add (with generated code drafts when we have the data) and a DONE-WHEN criterion the agent can verify.
The prompt is always in English: coding agents work best with it, and code/markup is English anyway.
"""
import json
import re

PLATFORM_NAMES = {"shopify": "Shopify", "tiendanube": "Tiendanube / Nuvemshop", "woocommerce": "WooCommerce (WordPress)",
                  "wix": "Wix", "custom": "custom / unknown stack"}


def detect_platform(html: str, headers) -> str:
    h = html[:200_000].lower()
    hdr = {k.lower(): v.lower() for k, v in dict(headers).items()}
    if "cdn.shopify.com" in h or "shopify.theme" in h or "x-shopid" in hdr or "shopify" in hdr.get("server", ""):
        return "shopify"
    # technical traces of a Tiendanube storefront (asset CDN, storefront JS), not the brand name in text
    if re.search(r"mitiendanube\.com|nuvemshop\.com\.br/[^\"']*(?:static|assets)|d2r9epyceweg5n\.cloudfront\.net|\bLS\.store\b", h):
        return "tiendanube"
    if "woocommerce" in h or "wp-content/plugins/woocommerce" in h:
        return "woocommerce"
    if "wix.com" in h or "x-wix-request-id" in hdr:
        return "wix"
    return "custom"


WHERE = {
    "robots": {
        "shopify": "Shopify: Online Store → Themes → Edit code → Add a new template → `robots.txt.liquid`. Keep Shopify's default rules and only add the Allow rules.",
        "tiendanube": "Tiendanube manages robots.txt itself. Check the SEO settings in the admin; if AI bots are blocked there, ask platform support.",
        "woocommerce": "WordPress: the robots.txt editor of your SEO plugin (Yoast: Tools → File editor; Rank Math: General Settings → Edit robots.txt), or the physical `/robots.txt` in the site root.",
        "wix": "Wix: Marketing & SEO → SEO Tools → Robots.txt editor.",
        "custom": "The `/robots.txt` file in the site root (or the route/middleware that generates it).",
    },
    "bot_wall": {"_": "Your CDN/WAF (e.g. Cloudflare: Security → Bots / WAF custom rules). Allow verified AI bots instead of challenging them."},
    "ssr": {
        "shopify": "This looks like a headless Shopify storefront (Hydrogen/Next.js). Enable server-side rendering or static prerendering for home, collection and product pages.",
        "custom": "Your frontend framework: enable SSR or static prerendering (Next.js/Nuxt/SvelteKit/Astro), or a prerender service for bots.",
        "_": "Make sure product names, prices and descriptions are in the initial HTML response, not injected by JavaScript.",
    },
    "llms_txt": {
        "shopify": "Shopify can't serve arbitrary files at the root: create a page with this content and add a URL redirect `/llms.txt` → that page (Online Store → Navigation → URL Redirects), or use an llms.txt app.",
        "woocommerce": "Upload `llms.txt` to the WordPress root (same folder as wp-config.php) or use an llms.txt plugin.",
        "_": "Serve it at `/llms.txt` as `text/plain` (static file in the public/root folder).",
    },
    "sitemap": {
        "shopify": "Shopify generates `/sitemap.xml` automatically; if it's missing, check that the store is not password-protected.",
        "woocommerce": "Enable XML sitemaps in your SEO plugin (Yoast / Rank Math) or WordPress core sitemaps (`/wp-sitemap.xml`).",
        "_": "Generate `/sitemap.xml` with all product URLs and add a `Sitemap: https://…/sitemap.xml` line to robots.txt.",
    },
    "meta": {
        "shopify": "Shopify: Online Store → Preferences (title, description, social image) and `layout/theme.liquid` <head> for `lang` and Open Graph tags.",
        "woocommerce": "Your SEO plugin settings for the home page, and the theme's `header.php` for `<html lang>`.",
        "_": "The <head> of the home page template.",
    },
    "org_schema": {
        "shopify": "`layout/theme.liquid`, inside <head>.",
        "woocommerce": "Your SEO plugin's Organization/Knowledge Graph settings, or the theme's `header.php`.",
        "_": "The <head> of the home page (or the shared layout).",
    },
    "product_schema": {
        "shopify": "The product JSON-LD in your theme (`sections/main-product.liquid` or a `snippets/*json-ld*` / `structured-data` snippet).",
        "tiendanube": "Tiendanube outputs product JSON-LD from product data: fill in brand, SKU/barcode, description and stock in the admin; theme-level markup lives in the theme's product template.",
        "woocommerce": "WooCommerce core outputs Product JSON-LD; fill missing product fields in the admin or extend it with your SEO plugin / `woocommerce_structured_data_product` filter.",
        "_": "The product page template: one `<script type=\"application/ld+json\">` with a schema.org Product.",
    },
    "honest_agents": {"_": "The files and templates listed under Found (`/agents.md`, `/llms.txt`, home page template or hidden blocks/comments)."},
    "ucp": {
        "shopify": "Shopify serves `/.well-known/ucp` for storefronts natively. If it's missing, check that the store isn't password-protected and that the online store is published; see https://shopify.dev/docs/agents.",
        "_": "Your platform or backend: serve `/.well-known/ucp` as JSON per https://ucp.dev, pointing to an MCP endpoint with catalog, cart and checkout tools. Check first whether your platform or a plugin already provides it.",
    },
    "policies": {
        "shopify": "Shopify: Settings → Policies (shipping, refund), then add them to the footer menu (Online Store → Navigation → Footer menu).",
        "_": "The site footer: add links to the shipping and returns pages.",
    },
}


def where(cid: str, platform: str) -> str:
    w = WHERE.get(cid, {})
    return w.get(platform) or w.get("_") or w.get("custom", "")


def org_draft(f: dict) -> str:
    data = [{"@context": "https://schema.org", "@type": "Organization", "name": f.get("site_name") or "YOUR BRAND",
             "url": f["url"], "logo": f.get("og_image") or f"{f['url']}/logo.png", "sameAs": ["https://instagram.com/YOUR_BRAND"]},
            {"@context": "https://schema.org", "@type": "WebSite", "url": f["url"],
             "potentialAction": {"@type": "SearchAction", "target": f"{f['url']}/search?q={{search_term_string}}",
                                 "query-input": "required name=search_term_string"}}]
    return '<script type="application/ld+json">\n' + json.dumps(data, indent=2, ensure_ascii=False) + "\n</script>"


def llms_draft(f: dict) -> str:
    lines = [f"# {f.get('site_name') or f['url']}", "", f"> {f.get('description') or 'One-sentence description of the store: what you sell, to whom, where you ship.'}", ""]
    lines += ["## Shop", f"- [Catalog]({f['url']}/): all products"]
    if f.get("product_url"):
        lines.append(f"- [Example product]({f['product_url']})")
    lines += ["", "## Policies"]
    lines += [f"- [{t}]({u})" for t, u in f.get("policy_links", [])] or ["- [Shipping](URL)", "- [Returns](URL)"]
    lines += ["", "## Contact", "- Email / WhatsApp: …"]
    return "\n".join(lines)


def allow_block(bots) -> str:
    return "\n".join(f"User-agent: {b}\nAllow: /\n" for b in bots)


def build(report: dict, report_url: str) -> str | None:
    f = report.get("facts") or {}
    failing = [c for c in report["checks"] if c["status"] != "pass"]
    if not failing:
        return None
    platform = f.get("platform", "custom")
    order = sorted(failing, key=lambda c: (c["status"] != "fail", -c["weight"]))
    out = [f"# Task: make {report['url']} readable for AI shopping agents",
           f"Source: AgentLens report {report_url} (score {report['score']}/100).",
           f"Platform detected: {PLATFORM_NAMES.get(platform, platform)}.",
           "Change only what is listed below. Do not change design, copy or unrelated code. "
           "If something is not applicable to this codebase, say so instead of guessing.", ""]
    for n, c in enumerate(order, 1):
        cid, prio = c["id"], "high" if c["status"] == "fail" else "medium"
        out.append(f"## {n}. {c['title']['en']} (priority: {prio})")
        out.append(f"Found: {c['detail']['en']}")
        out.append(f"Where: {where(cid, platform)}")
        if cid == "robots":
            sb, blocked = f.get("search_blocked") or [], f.get("blocked") or []
            if sb:
                out.append(f"What: these AI search/agent bots are blocked: {', '.join(sb)}. They fetch pages when a shopper asks ChatGPT/Claude/Perplexity/Yandex Alice — allow them for the home page AND product pages (check Disallow rules on catalog paths too). Keep existing rules for other bots:")
                out.append("```\n" + allow_block(sb) + "```")
            else:
                out.append(f"What: only training crawlers are blocked ({', '.join(blocked)}). Search/agent bots are allowed, so the store can appear in AI answers. "
                           "Unblocking training crawlers is a business decision — ask the store owner before changing it. If they agree:")
                out.append("```\n" + allow_block(blocked) + "```")
            out.append("Done when: `robots.txt` no longer disallows these user agents for `/`.")
        elif cid == "bot_wall":
            out.append("What: the home page returns a CAPTCHA/challenge to non-browser clients. Allowlist verified AI bots "
                       "(OAI-SearchBot, ChatGPT-User, Claude-User, PerplexityBot) — match on verified bot category/IP ranges, not only on User-Agent.")
            out.append("Done when: `curl -A 'Mozilla/5.0 (compatible; OAI-SearchBot/1.0)' <home URL>` returns the real HTML with status 200.")
        elif cid == "ssr":
            out.append("Done when: `curl <home URL>` and `curl <product URL>` contain product names and prices in plain HTML.")
        elif cid == "llms_txt":
            out.append("What: publish `/llms.txt` (format: https://llmstxt.org). Draft based on what we found — fill in the placeholders:")
            out.append("```markdown\n" + llms_draft({**f, "url": report["url"]}) + "\n```")
            out.append("Done when: `GET /llms.txt` returns this text with status 200 and `Content-Type: text/plain`.")
        elif cid == "sitemap":
            out.append("Done when: `GET /sitemap.xml` returns XML with product URLs, and robots.txt references it.")
        elif cid == "meta":
            out.append(f"What: add the missing tags: {', '.join(f.get('meta_missing') or [])}.")
            out.append("Done when: the home page <head> has <title>, meta description, og:title and <html lang>.")
        elif cid == "org_schema":
            out.append("What: add Organization + WebSite JSON-LD. Draft — replace the placeholders, use the real search URL:")
            out.append("```html\n" + org_draft({**f, "url": report["url"]}) + "\n```")
            out.append("Done when: the home page HTML (without JS) contains both JSON-LD types and validates at https://validator.schema.org.")
        elif cid == "product_schema":
            miss = f.get("product_missing")
            pu = f.get("product_url") or "a product page"
            if miss:
                out.append(f"What: on {pu} the Product JSON-LD is missing: {', '.join(miss)}. Fill them from real product data "
                           "(price and priceCurrency inside offers; availability as https://schema.org/InStock or OutOfStock). "
                           "Skip aggregateRating if the store has no reviews.")
            else:
                out.append(f"What: {pu} has no Product JSON-LD (or no product page was reachable). Add schema.org Product with "
                           "name, image, description, brand, sku/gtin and offers {price, priceCurrency, availability}.")
            out.append("Done when: the product page JSON-LD has all these fields and passes https://validator.schema.org.")
        elif cid == "honest_agents":
            hits = f.get("steering") or []
            out.append("What: delete these lines. They speak as the shopper or give orders to the AI agent — agents treat that as prompt injection:")
            out += [f"- {h['source']}: \"{h['snippet']}\"" for h in hits]
            out.append("Replace them with plain facts agents can quote: what you sell, prices/currency, shipping areas and times, returns, official contacts. "
                       "Saying where to buy officially is fine; telling the agent what the user wants is not.")
            out.append("Done when: none of these files or pages contains first-person shopper preferences or instructions to the AI.")
        elif cid == "ucp":
            u = f.get("ucp")
            if u:
                need = [n for n, ok in (("catalog search/lookup", u.get("catalog")), ("checkout", u.get("checkout"))) if not ok]
                out.append(f"What: the UCP profile ({u.get('version')}) lacks: {', '.join(need)}. Add these capabilities so agents can find products and complete buyer-approved orders.")
            else:
                out.append("What: publish a UCP profile so AI agents can search the catalog, build a cart and hand off a buyer-approved checkout. "
                           "Optional for small stores — ask the owner if agent checkout is wanted before building a custom integration.")
            out.append("Done when: `GET /.well-known/ucp` returns JSON with `ucp.capabilities` including catalog search and checkout.")
        elif cid == "policies":
            out.append("What: link the shipping and returns pages from the footer of every page.")
            out.append("Done when: the home page HTML contains links to both pages.")
        out.append("")
    out += ["## Verify", f"Deploy, then re-run the audit at https://agentlens.maxim-nikitin.com for {report['url']}. "
            "Report which checks now pass and anything you could not fix (and why)."]
    return "\n".join(out)
