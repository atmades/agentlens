"""Frontend sanity: inline JS parses and every translation key exists in en, es and ru (needs Node, skipped otherwise)."""
import json, shutil, subprocess
from pathlib import Path

import pytest

HTML = (Path(__file__).parent.parent / "app" / "static" / "index.html").read_text()
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")

NODE = r"""
const fs = require('fs');
const html = fs.readFileSync(process.argv[1], 'utf8');
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
scripts.forEach(s => new Function(s));                       // syntax check
const main = scripts[scripts.length - 1];
const head = main.slice(main.indexOf('const I={'), main.indexOf('let lang='));
const location = {origin: 'https://x'}, document = {}, navigator = {language: 'en'};
const I = new Function('location', 'document', 'navigator', head + '; return I;')(location, document, navigator);
const keys = l => Object.keys(I[l]).sort();
console.log(JSON.stringify({en: keys('en'), es: keys('es'), ru: keys('ru'),
  tr: ['en', 'es', 'ru'].map(l => Object.keys(I[l].tr || {}).sort().join(','))}));
"""


def test_inline_js_parses_and_translations_match(tmp_path):
    f = tmp_path / "index.html"
    f.write_text(HTML)
    out = subprocess.run(["node", "-e", NODE, str(f)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    k = json.loads(out.stdout)
    assert k["en"] == k["es"] == k["ru"], {"missing_in_es": set(k["en"]) - set(k["es"]), "missing_in_ru": set(k["en"]) - set(k["ru"])}
    assert len(set(k["tr"])) == 1


def test_static_text_for_crawlers():
    """AgentLens must stay readable without JavaScript (it audits exactly that)."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(HTML, "html.parser")
    for s in soup(["script", "style"]):
        s.decompose()
    assert len(soup.get_text(" ", strip=True)) > 500
