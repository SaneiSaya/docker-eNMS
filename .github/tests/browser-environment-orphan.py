"""Actual Chrome review/apply on the disposable Compose CI environment."""
from hashlib import sha256
from pathlib import Path
from subprocess import run
from sys import argv, executable
import json
import os
import re

FOLDER = "browser-environment-ci"
WORKFLOW = "Browser migration fixture"
ORPHAN = "Browser migration detached fixture"
EDGE = "Browser migration retained edge"

def container(*args, capture=False):
    return run(["docker", "compose", "exec", "-T", "-e", "ENMS_BROWSER_MIGRATION_CI=1",
                "enms", "python", ".github/tests/browser-environment-orphan.py", *args],
               text=True, check=True, capture_output=capture).stdout

def stage(with_evidence=False):
    from tempfile import TemporaryDirectory
    import sqlite3
    import yaml

    target = Path("/eNMS/files/migrations") / FOLDER
    target.mkdir(mode=0o700, exist_ok=with_evidence)
    (target / "metadata.yaml").write_text("version: 4.6\n")
    services = [{"name": WORKFLOW, "type": "workflow", "scoped_name": WORKFLOW,
                 "services": ["[Shared] Start", "[Shared] End"],
                 "tasks": ["Browser omitted schedule"]}]
    edges = [{"name": EDGE, "type": "workflow_edge", "subtype": "success",
              "workflow": WORKFLOW, "source": "[Shared] Start", "destination": "[Shared] End"},
             {"name": ORPHAN, "id": 55002, "type": "workflow_edge", "subtype": "success"}]
    (target / "service.yaml").write_text(yaml.safe_dump(services))
    archive = target / "workflow_edge.yaml"
    archive.write_text(yaml.safe_dump(edges))
    if not with_evidence:
        return
    directory = Path(os.environ.get("ENMS_MIGRATION_EVIDENCE_DIR", "/run/enms-migration-evidence"))
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="enms-browser-source-") as tmp:
        backup = Path(tmp) / "source.sqlite"
        with sqlite3.connect(backup) as db:
            db.execute("CREATE TABLE workflow_edge (id INTEGER PRIMARY KEY, name TEXT, subtype TEXT, "
                       "workflow_id INTEGER, source_id INTEGER, destination_id INTEGER)")
            db.execute("INSERT INTO workflow_edge VALUES (55002, ?, 'success', NULL, NULL, NULL)", (ORPHAN,))
        db.close()
        run([executable, "scripts/verify_workflow_orphans.py", str(backup), str(archive), "--stage", str(directory)],
            capture_output=True, text=True, check=True)
    digest = sha256(archive.read_bytes()).hexdigest()
    path = directory / (digest + ".json")
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(path.read_text())["edges"] == [{"row": 2, "id": 55002, "name": ORPHAN}]

def assert_state(count):
    from sqlalchemy import create_engine, text

    with create_engine(os.environ["DATABASE_URL"]).connect() as db:
        for table, names in (("service", [WORKFLOW]), ("workflow_edge", [EDGE, ORPHAN])):
            for name in names:
                found = db.execute(text(f"SELECT count(*) FROM `{table}` WHERE name=:name"), {"name": name}).scalar_one()
                assert found == (0 if name == ORPHAN else count), (table, name, found)

def browser():
    from playwright.sync_api import expect, sync_playwright

    assert os.environ.get("GITHUB_ACTIONS") == "true" and os.environ["COMPOSE_PROJECT_NAME"].startswith("enmsinstaller")
    password = next(line.partition("=")[2].strip().strip("'\"") for line in Path(".env").read_text().splitlines()
                    if line.startswith("ENMS_ADMIN_PASSWORD="))
    container("stage")
    container("before")
    with sync_playwright() as driver:
        chrome = driver.chromium.launch(channel="chrome")
        page = chrome.new_page()
        page.goto("http://127.0.0.1:5000/login", wait_until="domcontentloaded")
        page.locator('[name="username"]').fill("admin")
        page.locator('[name="password"]').fill(password)
        page.get_by_role("button", name="Sign in").click()
        page.wait_for_url("**/dashboard")
        page.wait_for_function("typeof window.eNMS?.administration?.showMigrationPanel === 'function'")
        page.evaluate("window.eNMS.administration.showMigrationPanel()")
        form = page.locator("#migration-form")
        purpose = form.locator("#migration-purpose")
        expect(purpose).to_have_value("portable")
        purpose.select_option("environment")
        expect(form.locator("#migration-credential-policy")).to_have_value("definitions_only")
        form.locator('[name="name"]').fill(FOLDER)
        form.locator('[name="import_export_types"]').select_option(["service", "workflow_edge"])
        expect(form.locator('[name="verified_orphan_edges"]')).to_have_count(0)
        expected_response = lambda response: response.url.endswith("/migration_import") and response.request.method == "POST"
        with page.expect_response(expected_response) as unverified:
            form.get_by_role("button", name="Review import", exact=True).click()
        assert unverified.value.json().get("alert"), "Unverified orphan should block the review"
        expect(form.get_by_role("button", name=re.compile("^Apply "))).to_have_count(0)
        container("before")
        container("evidence")
        with page.expect_response(expected_response) as review:
            form.get_by_role("button", name="Review import", exact=True).click()
        assert not review.value.json().get("alert"), "Browser review reported a migration error"
        panel = form.locator("#environment-migration-review")
        expect(panel.get_by_text(ORPHAN, exact=False)).to_be_visible()
        panel.get_by_text("Scheduled task associations not restored (1)", exact=True).click()
        expect(panel.get_by_text("Browser omitted schedule", exact=False)).to_be_visible()
        apply = panel.get_by_role("button", name=re.compile("Apply migration and exclude 1 verified orphan"))
        expect(apply).to_be_enabled()
        container("before")
        with page.expect_response(expected_response) as completed:
            apply.click()
        result = completed.value.json()
        assert result.get("response") and not result.get("alert"), "Browser Apply did not succeed"
        container("after")
        chrome.close()

if __name__ == "__main__":
    if len(argv) == 1:
        browser()
    else:
        assert os.environ.get("ENMS_BROWSER_MIGRATION_CI") == "1"
        if argv[1] in ("stage", "evidence"):
            stage(with_evidence=argv[1] == "evidence")
        elif argv[1] in ("before", "after"):
            assert_state(int(argv[1] == "after"))
        else:
            raise ValueError("Unexpected fixture command")
