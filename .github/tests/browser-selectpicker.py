"""Exercise the vendored picker with the same JS and CSS used by the app."""
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

assets = Path(__file__).resolve().parents[2] / "eNMS/static/lib"
with sync_playwright() as driver:
    browser = driver.chromium.launch(channel="chrome")
    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_content("""
        <select id="credential"><option>Default</option><option>Named</option></select>
        <select id="devices" multiple data-live-search="true">
          <option>London</option><option>Denver</option><option disabled>Offline</option>
        </select>
    """)
    for css in ("bootstrap/css/bootstrap.min.css", "bootstrap-select/bootstrap-select.min.css"):
        page.add_style_tag(path=assets / css)
    for script in ("jquery/jquery.min.js", "bootstrap/bootstrap.min.js",
                   "bootstrap-select/bootstrap-select.min.js"):
        page.add_script_tag(path=assets / script)
    assert page.evaluate("jQuery.fn.jquery") == "3.6.4"
    assert page.evaluate("$.fn.selectpicker.Constructor.VERSION") == "1.13.18"
    page.evaluate("$('select').selectpicker()")
    page.locator('button[data-id="credential"]').click()
    page.locator(".dropdown-menu li a:visible").get_by_text("Named", exact=True).click()
    expect(page.locator("#credential")).to_have_value("Named")
    page.locator('button[data-id="devices"]').click()
    search = page.locator(".bs-searchbox input")
    search.fill("den")
    page.locator(".dropdown-menu li a:visible").get_by_text("Denver", exact=True).click()
    search.fill("lon")
    page.locator(".dropdown-menu li a:visible").get_by_text("London", exact=True).click()
    expect(page.locator("#devices")).to_have_values(["London", "Denver"])
    page.keyboard.press("Escape")
    page.evaluate("""() => {
        $('#devices option:first').prop('disabled', true).prop('selected', false);
        $('#devices').selectpicker('refresh');
    }""")
    expect(page.locator("#devices")).to_have_values(["Denver"])
    expect(page.locator('button[data-id="devices"]')).to_contain_text("Denver")
    assert not errors, errors
    browser.close()
