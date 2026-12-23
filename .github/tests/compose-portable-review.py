"""Exercise the guarded portable UX flow over REST against a disposable CI stack."""
from base64 import b64encode
from os import environ
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
import json
from urllib.request import Request, urlopen

from sqlalchemy import create_engine, text
import yaml


assert environ.get("ENMS_FULL_MIGRATION_CI") == "1"
engine = create_engine(environ["DATABASE_URL"], pool_pre_ping=True)
authorization = b64encode(f"admin:{environ['ENMS_ADMIN_PASSWORD']}".encode()).decode()


def query(statement, **parameters):
    with engine.connect() as connection:
        return connection.execute(text(statement), parameters).all()


def migrate(folder, **overrides):
    data = {
        "name": folder, "import_export_types": ["credential"], "import_mode": "portable",
        "credential_policy": "definitions_only", **overrides,
    }
    req = Request("http://127.0.0.1:5000/rest/migrate/import", data=json.dumps(data).encode(), headers={
        "Content-Type": "application/json", "Authorization": f"Basic {authorization}",
    })
    with urlopen(req, timeout=30) as response:
        return json.load(response)


name = f"CI portable credentials {token_hex(6)}"
with TemporaryDirectory(prefix="portable-review-ci-", dir=Path("files/migrations")) as directory:
    folder = Path(directory)
    metadata = folder / "metadata.yaml"
    metadata.write_text("version: 4.6\nschema_version: 1\nsecret_encoding: fernet\n")
    credentials = folder / "credential.yaml"
    record = {"name": name, "type": "credential", "username": "fixture", "password": "unreadable-test-value"}
    credentials.write_text(yaml.safe_dump([record]))
    audit = "SELECT COUNT(*) FROM changelog WHERE content LIKE 'Automation import %'"
    before = query(audit)
    # Older native exports need not contain every model selected by the
    # recommended defaults. Report all missing selections before parsing rows.
    with TemporaryDirectory(prefix="legacy-manifest-ci-", dir=Path("files/migrations")) as legacy_dir:
        legacy = Path(legacy_dir)
        present = ["user", "group", "credential", "device", "pool", "service", "workflow_edge"]
        for model in present:
            (legacy / f"{model}.yaml").write_text("[]")
        incomplete = migrate(
            legacy.name, import_export_types=present + ["link", "network"],
            import_mode="environment", preflight_only=True,
        )
        assert not incomplete.get("review_token") and query(audit) == before
        report = incomplete["compatibility_report"]
        assert len(report["errors"]) == 1, report
        assert all(file in report["errors"][0] for file in ("link.yaml", "network.yaml")), report
        assert all(f"{model}.yaml" not in report["errors"][0] for model in present), report
        assert "Unselect" in report["errors"][0], report
        assert not query("SELECT id FROM credential WHERE name=:name", name=name)
    blocked = migrate(folder.name, import_export_types=["group"], preflight_only=True)
    assert blocked.get("alert") and not blocked.get("review_token"), blocked
    blocked = migrate(folder.name, import_export_types=["pool"], preflight_only=True)
    assert blocked.get("alert") and query(audit) == before, blocked
    preview = migrate(folder.name, preflight_only=True)
    assert preview.get("review_token") and query(audit) == before, preview
    assert not query("SELECT id FROM credential WHERE name=:name", name=name)
    missing_approval = migrate(folder.name, confirm_compatibility=True)
    assert missing_approval.get("alert"), missing_approval
    record["username"] = "changed-fixture"
    credentials.write_text(yaml.safe_dump([record]))
    stale = migrate(folder.name, confirm_compatibility=True, review_token=preview["review_token"])
    assert stale.get("alert") and not query("SELECT id FROM credential WHERE name=:name", name=name), stale
    record["username"] = "fixture"
    credentials.write_text(yaml.safe_dump([record]))
    applied = migrate(folder.name, confirm_compatibility=True, review_token=preview["review_token"])
    assert applied.get("response") and not applied.get("alert"), applied
    saved = query("SELECT username, password FROM credential WHERE name=:name", name=name)
    assert len(saved) == 1 and saved[0][0] == "fixture" and saved[0][1] in (None, ""), saved

print("Portable review was read-only, required explicit approval, and excluded private values.")
