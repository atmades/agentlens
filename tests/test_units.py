"""Pure functions: URL heuristics, robots parsing, app detection, SSRF guard, fix prompt."""
import pytest
from urllib.robotparser import RobotFileParser

from app import audit, fixprompt

B = "https://shop.example"


@pytest.mark.parametrize("path,expected", [
    ("/products/wool-runner", True), ("/productos/mate", True), ("/catalog/linen/firenze_naturale_/", True),
    ("/p/MLA123456", True), ("/item/42", True),
    ("/products/digital-gift-cards", False),   # gift cards are not real products
    ("/ajax/home/products/4704/", False),      # AJAX fragment that only looks like a product
    ("/api/products/1", False), ("/catalog/linen/", False), ("/collections/linen/", False), ("/glossary/P/1", False),
])
def test_is_product(path, expected):
    assert audit.is_product(B + path, B) is expected


def test_is_product_other_host():
    assert audit.is_product("https://other.example/products/x", B) is False


def test_normalize_url():
    assert audit.normalize_url("  Allbirds.com/products/x?y=1 ") == "https://Allbirds.com"
    with pytest.raises(audit.AuditError):
        audit.normalize_url("https://")


def test_ssrf_guard_blocks_internal(monkeypatch):
    monkeypatch.setattr(audit, "ALLOW_PRIVATE", False)
    for host in ("localhost", "127.0.0.1", "10.0.0.5", "169.254.169.254"):
        with pytest.raises(audit.AuditError):
            audit.guard_ssrf(host)


def test_yandex_rule_covers_all_yandex_bots_and_paths():
    rp = RobotFileParser()
    rp.parse("User-agent: Yandex\nDisallow: /catalog/\n\nUser-agent: GPTBot\nDisallow: /\n".splitlines())
    assert rp.can_fetch("YandexBot", B + "/") and not rp.can_fetch("YandexBot", B + "/catalog/a/b/")
    assert not rp.can_fetch("YandexAdditional", B + "/catalog/a/b/")
    assert not rp.can_fetch("GPTBot", B + "/") and rp.can_fetch("ClaudeBot", B + "/catalog/a/b/")
    assert {"YandexBot", "YandexAdditional"} <= set(audit.SEARCH_BOTS)


class R:
    def __init__(self, code, text):
        self.status_code, self.text = code, text


def test_detect_app_from_page():
    a = audit.detect_app('<meta name="apple-itunes-app" content="app-id=6760832175">'
                         '<a href="https://www.rustore.ru/catalog/app/ru.shop.app">', None, None)
    assert a["has_app"] and a["ios"] == "6760832175" and a["rustore"] == "ru.shop.app"


def test_detect_app_ignores_empty_platform_defaults():
    """Shopify serves empty association files for every store: that is not an app."""
    a = audit.detect_app("<p>shop</p>", R(200, '{"applinks":{"apps":[],"details":[]}}'), R(200, "[]"))
    assert a["has_app"] is False


def test_detect_app_from_wellknown():
    a = audit.detect_app("", R(200, '{"applinks":{"details":[{"appIDs":["ABCDE12345.com.shop.app"]}]}}'),
                         R(200, '[{"target":{"namespace":"android_app","package_name":"com.shop.app"}}]'))
    assert a["has_app"] and a["android"] == "com.shop.app"
    assert set(a["via"]) == {"apple-app-site-association", "assetlinks.json"}


@pytest.mark.parametrize("html,platform", [
    ('<script src="https://cdn.shopify.com/s/x.js">', "shopify"), ('<link href="https://acdn.mitiendanube.com/stores/1/theme.css">', "tiendanube"), ("<p>Crea tu tienda con Tiendanube</p>", "custom"),
    ('<link href="/wp-content/plugins/woocommerce/a.css">', "woocommerce"), ("<p>hi</p>", "custom"),
])
def test_detect_platform(html, platform):
    assert fixprompt.detect_platform(html, {}) == platform


def _report(**facts):
    chk = lambda cid, st, w=10: {"id": cid, "status": st, "weight": w, "title": {"en": cid}, "detail": {"en": "d"}, "fix": {"en": "f"} if st != "pass" else None}
    return {"url": B, "score": 50, "facts": {"platform": "shopify", **facts},
            "checks": [chk("robots", "fail", 20), chk("org_schema", "fail"), chk("llms_txt", "warn", 5), chk("sitemap", "pass")]}


def test_fix_prompt_lists_only_actually_blocked_bots():
    p = fixprompt.build(_report(blocked=["GPTBot", "ChatGPT-User"], search_blocked=["ChatGPT-User"], site_name="Shop"), B + "/r/x")
    robots = p.split("## 1.")[1].split("## 2.")[0]
    assert "User-agent: ChatGPT-User" in robots and "User-agent: GPTBot" not in robots
    assert "layout/theme.liquid" in p                 # platform-specific place to change
    assert '"name": "Shop"' in p                      # Organization draft uses real data
    assert "## Verify" in p and "sitemap" not in p.lower().split("## verify")[0].split("##")[-1]


def test_fix_prompt_training_bots_need_owner_decision():
    p = fixprompt.build(_report(blocked=["GPTBot"], search_blocked=[]), B + "/r/x")
    assert "business decision" in p


def test_fix_prompt_none_when_all_pass():
    r = _report()
    for c in r["checks"]:
        c["status"], c["fix"] = "pass", None
    assert fixprompt.build(r, "x") is None


def _signals(html, platform="custom", candidates=False, sitemap=""):
    from bs4 import BeautifulSoup
    return audit.store_signals(html, platform, BeautifulSoup(html, "html.parser"), candidates, sitemap)


@pytest.mark.parametrize("html,platform,is_store", [
    ('<a href="/cart">Cart</a>', "custom", True),
    ("<button>Añadir al carrito</button>", "custom", True),
    ("<p>Mate $ 25.000</p><p>Bombilla $ 9.000</p><p>Yerba $ 4.500</p>", "custom", False),   # prices alone: could be a pricing page
    ('<p>Plan $ 29</p><p>Pro $ 59</p><p>Max $ 99</p><a href="/signup">Start</a>', "custom", False),
    ('<script type="application/ld+json">{"@type":"Product","name":"x"}</script>', "custom", True),
    ("<p>hi</p>", "shopify", True),
    ("<h1>Portfolio</h1><p>Product designer since 2015. Contact me.</p>", "custom", False),
    ("<h1>Blog</h1><p>We raised $5,000,000 in 2024.</p>", "custom", False),   # one sum is not a price list
])
def test_store_signals(html, platform, is_store):
    assert any(x in audit.STRONG_SIGNALS for x in _signals(html, platform)) is is_store


def test_store_signals_from_sitemap():
    assert "product_urls" in _signals("<p>x</p>", sitemap="<loc>https://s.com/products/a</loc>")
