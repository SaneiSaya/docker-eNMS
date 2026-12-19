"""Render the shipping templates to protect visible eNMS branding."""
import json
import re
from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader, select_autoescape


ROOT = Path(__file__).resolve().parents[2]
env = Environment(loader=FileSystemLoader(ROOT / "eNMS/templates"),
                  autoescape=select_autoescape())
env.globals["url_for"] = lambda endpoint, filename="", **kwargs: f"/{endpoint}/{filename}"
env.globals["csrf_token"] = lambda: "fixture"
version = json.loads((ROOT / "package.json").read_text())["version"]
rbac = json.loads((ROOT / "setup/rbac.json").read_text())
user = {"name": "ENMS-fixture-user", "is_admin": True}
context = {
    key: {} for key in (
        "names", "automation", "configuration_properties", "form_properties",
        "parameters", "relationships", "subtypes", "table_properties", "visualization",
        "properties",
    )
}
context.update(
    current_user=user, user=user, rbac=rbac, version=version,
    file_path="/fixture", server_url="/fixture", endpoint="dashboard",
    settings={"app": {"documentation_url": "/docs/"}, "docs": {"dashboard": ""}},
    themes={"default": "default", "themes": {"dark": {"name": "Dark"}}},
    time="2026-12-12 12:34",
)
fake_field = lambda **kwargs: ""
form = SimpleNamespace(csrf_token="", authentication_method=fake_field,
                       username=fake_field, password=fake_field)
login = env.get_template("login.html").render(**context, login_form=form)
assert "<title>eNMS | Sign in</title>" in login
assert '<h1 class="product-wordmark">eNMS</h1>' in login
assert "/static/css/branding.css" in login
for theme in ("default", "dark"):
    for small_menu in (False, True):
        user.update(theme=theme, small_menu=small_menu)
        dashboard = env.get_template("dashboard.html").render(**context)
        assert re.search(r"<title>eNMS \|\s*Dashboard\s*</title>", dashboard)
        assert re.search(r'<h3 id="eNMS"[^>]*>eNMS</h3>', dashboard)
        assert re.search(r'<h3 id="eNMS-version"[^>]*>v' + re.escape(version) + r'</h3>', dashboard)
        assert 'href="#product-about" data-toggle="modal"' in dashboard
        assert 'aria-labelledby="product-about-title"' in dashboard
        assert 'id="product-about-title">About eNMS</h2>' in dashboard
        assert f'<p class="product-version">Version {version}</p>' in dashboard
        assert f"/static/css/themes/{theme}.css" in dashboard
        assert "/static/css/branding.css" in dashboard
        assert f'<body class="nav-{"sm" if small_menu else "md"}">' in dashboard
        assert user["name"] in dashboard, "Presentation must not change account names"
error = env.get_template("error.html").render(**context, error=404)
assert "<title>eNMS | 404</title>" in error
print("Verified eNMS branding in rendered login, dashboard, navigation, About, and error pages.")
