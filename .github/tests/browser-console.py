"""Check the disposable Compose installation with real browser engines."""
import re
from pathlib import Path
from urllib.parse import urlsplit

from fontTools.ttLib import TTFont
from playwright.sync_api import sync_playwright

lib = Path("eNMS/static/lib")
# DevTools may fetch maps without emitting Playwright console events.
for asset in lib.rglob("*"):
    if asset.suffix in (".js", ".css"):
        source = asset.read_text(encoding="utf-8")
        assert not re.search(r"(?:/[/*][#@])\s*sourceMappingURL\s*=", source), asset

editor = (lib / "jsoneditor/jsoneditor.min.js").read_text(encoding="utf-8")
assert not re.search(r"window\.controllers\b", editor, re.I)

font = TTFont(lib / "fonts/fontawesome-webfont.woff2")
glyphs = font["glyf"]
for name in font.getGlyphOrder():
    glyph = glyphs[name]
    if glyph.numberOfContours:
        def bounds():
            return glyph.xMin, glyph.yMin, glyph.xMax, glyph.yMax
        original = bounds()
        glyph.recalcBounds(glyphs)
        assert original == bounds(), name

password = next(line.split("=", 1)[1] for line in Path(".env").read_text().splitlines()
                if line.startswith("ENMS_ADMIN_PASSWORD="))


def check(browser):
    page = browser.new_page()
    issues = []
    page.on("pageerror", lambda exc: issues.append("uncaught " + exc.name))
    def console(msg):
        if msg.type == "error" or re.search(
            r"window\.controllers|glyph bbox|source map error|downloadable font:", msg.text, re.I
        ):
            issues.append(msg.type + " " + msg.text[:150])
    page.on("console", console)
    def response(res):
        if res.status >= 400 and "/static/" in urlsplit(res.url).path:
            issues.append(str(res.status) + " " + urlsplit(res.url).path)
    page.on("response", response)
    page.goto("http://127.0.0.1:5000/login")
    page.locator('[name="username"]').fill("admin")
    page.locator('[name="password"]').fill(password)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url("**/dashboard")
    page.wait_for_function("typeof window.eNMS?.administration?.showMigrationPanel === 'function'")
    page.evaluate("window.eNMS.administration.showMigrationPanel()")
    page.locator("#migration-purpose").wait_for()
    if not page.evaluate("typeof window.JSONEditor === 'function'"):
        page.add_script_tag(url="/static/lib/jsoneditor/jsoneditor.min.js")
    page.evaluate("""async () => {
        const node = document.createElement('div');
        document.body.appendChild(node);
        const editor = new JSONEditor(node, {mode:'code'});
        editor.set({checked:true});
        if (!editor.get().checked) throw Error('Editor round trip failed');
        const fonts = await document.fonts.load('16px FontAwesome', '\\uf013');
        if (!fonts.length) throw Error('Missing icon font');
        await document.fonts.ready;
        editor.destroy?.();
        node.remove();
    }""")
    page.close()
    assert not issues, issues[:10]


with sync_playwright() as driver:
    failures = []
    for engine, options in [(driver.chromium, {"channel": "chrome"}), (driver.firefox, {})]:
        browser = engine.launch(**options)
        try:
            check(browser)
            print("PASS", engine.name, browser.version)
        except Exception as exc:
            failures.append((engine.name, str(exc)[:700]))
        finally:
            browser.close()
    assert not failures, failures
