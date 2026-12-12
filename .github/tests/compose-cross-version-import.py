"""Disposable Compose regression for guarded imports from the genuine bundled 4.5 export.

Project must be a clean, isolated CI instance. This script imports only sanitized,
inert fixtures. It never starts a workflow, runs a service, or targets a device.
"""
from base64 import b64encode
from copy import deepcopy
from hashlib import sha256
from html.parser import HTMLParser
from http.cookiejar import CookieJar
from io import BytesIO
from importlib.util import module_from_spec, spec_from_file_location
import json
from os import environ
from pathlib import Path
from secrets import token_hex
from tarfile import DIRTYPE, TarInfo, open as open_tar
from tempfile import TemporaryDirectory
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen

from sqlalchemy import create_engine, text
import yaml


BASE = "http://127.0.0.1:5000"
SCHEDULER = "http://enms-scheduler:8000"
MIGRATIONS = Path("/eNMS/files/migrations")
ENGINE = create_engine(environ["DATABASE_URL"], pool_pre_ping=True)
ADMIN_PASSWORD = environ["ENMS_ADMIN_PASSWORD"]
ADMIN = b64encode(f"admin:{ADMIN_PASSWORD}".encode()).decode()
LEGACY_WORKFLOW = "Basic Superworkflow"
LEGACY_CHILDREN = ("Before Placeholder", "After Placeholder")
BUILTINS = ("[Shared] Start", "[Shared] End", "[Shared] Placeholder")
APPLICATION_MODELS = ["service", "workflow_edge", "task"]
spec = spec_from_file_location("migration_yaml", "/eNMS/eNMS/migration_yaml.py")
migration_yaml = module_from_spec(spec)
spec.loader.exec_module(migration_yaml)



class CSRFParser(HTMLParser):
    token = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("name") == "csrf_token":
            self.token = attrs.get("value")


def open_web_session():
    browser = build_opener(HTTPCookieProcessor(CookieJar()))
    login = CSRFParser()
    with browser.open(f"{BASE}/login", timeout=10) as page:
        login.feed(page.read().decode())
    assert login.token, "Could not get the login CSRF token"
    body = urlencode({
        "csrf_token": login.token,
        "username": "admin",
        "password": ADMIN_PASSWORD,
        "authentication_method": "database",
    }).encode()
    with browser.open(Request(f"{BASE}/login", data=body), timeout=15) as result:
        assert urlsplit(result.geturl()).path != "/login", "Bootstrap credential did not authenticate"
    return browser, login.token


def query(statement, **values):
    with ENGINE.connect() as connection:
        return [tuple(row) for row in connection.execute(text(statement), values)]


def counts():
    return tuple(query(f"SELECT COUNT(*) FROM `{table}`")[0][0] for table in
                 ("service", "workflow_edge", "task", "user", "credential"))


def guard_snapshot():
    user = query("SELECT id, password, is_admin FROM `user` WHERE name='admin'")[0]
    service = query(
        "SELECT id, name, scoped_name, type, skip_value FROM service "
        "WHERE name IN (:start, :end, :placeholder) ORDER BY name",
        start=BUILTINS[0], end=BUILTINS[1], placeholder=BUILTINS[2],
    )
    assert len(service) == len(BUILTINS), "Expected the baseline built-in services"
    assert all(environ[key] for key in ("FERNET_KEY", "SECRET_KEY"))
    return {
        "admin_id": user[0],
        "admin_credential_fingerprint": sha256(str(user[1]).encode()).digest(),
        "admin_flag": user[2],
        "builtins": service,
        "configuration_fingerprint": sha256((Path(environ["SETUP_DIR"]) / "settings.json").read_bytes()).digest(),
        "fernet_fingerprint": sha256(environ["FERNET_KEY"].encode()).digest(),
        "signing_key_fingerprint": sha256(environ["SECRET_KEY"].encode()).digest(),
    }


def fixture(prefix):
    """Read 4.5 metadata and the topology of the upstream Basic Superworkflow.

    Whitelist only the needed properties; rename to avoid touching upstream/demo
    records, replace code with a no-op, and use no devices, secrets, or accounts.
    """
    example = MIGRATIONS / "examples"
    metadata = yaml.safe_load((example / "metadata.yaml").read_text())
    assert str(metadata["version"]) == "4.5"
    table = {row["name"]: row for row in migration_yaml.load_migration_yaml((example / "service.yaml").read_text())}
    names = {LEGACY_WORKFLOW: prefix}
    for scoped_name in LEGACY_CHILDREN:
        names[f"[{LEGACY_WORKFLOW}] {scoped_name}"] = f"[{prefix}] {scoped_name}"
    fields = ("scoped_name", "type", "run_method", "shared", "skip_value")
    services = []
    for name, replacement in names.items():
        upstream = table[name]
        row = {field: upstream[field] for field in fields}
        row["name"] = replacement
        if name == LEGACY_WORKFLOW:
            row["scoped_name"] = replacement
            row["services"] = [names.get(child, child) for child in upstream["services"]]
            assert set(row["services"]) <= (set(names.values()) | set(BUILTINS)), row["services"]
        else:
            row["source_code"] = "pass"
            # Historical stored boolean-looking skip value, tested as a compatibility variant.
            row["skip_value"] = "True"
        services.append(row)

    edges = []
    for legacy_edge in yaml.safe_load((example / "workflow_edge.yaml").read_text()):
        if legacy_edge["workflow"] != LEGACY_WORKFLOW:
            continue
        row = {key: legacy_edge[key] for key in ("type", "subtype", "label", "source", "destination")}
        row["name"] = f"{prefix} edge {len(edges) + 1}"
        row["workflow"] = prefix
        for endpoint in ("source", "destination"):
            row[endpoint] = names.get(row[endpoint], row[endpoint])
        edges.append(row)
    assert len(services) == 3 and len(edges) == 4, "Historical fixture layout changed"

    historical_task = yaml.safe_load((MIGRATIONS / "default" / "task.yaml").read_text())[0]
    assert historical_task["name"] == "Cluster Monitoring"
    task = {key: historical_task[key] for key in
            ("type", "description", "frequency", "frequency_unit", "scheduling_mode", "initial_payload")}
    task.update(name=f"{prefix} task", service=prefix, is_active=True)
    return {**metadata, "service": prefix}, {
        "service": services, "workflow_edge": edges, "task": [task],
    }


def as_archive(metadata, rows):
    root = "compatibility-fixture"
    packed = BytesIO()
    with open_tar(fileobj=packed, mode="w:gz") as archive:
        folder = TarInfo(root)
        folder.type = DIRTYPE
        archive.addfile(folder)
        data = {"metadata": metadata, **rows}
        for name, contents in data.items():
            payload = yaml.safe_dump(contents).encode()
            info = TarInfo(f"{root}/{name}.yaml")
            info.size = len(payload)
            archive.addfile(info, BytesIO(payload))
    return packed.getvalue()


def upload(browser, csrf, archive, *, confirmed=False):
    boundary = f"enms-ci-{token_hex(16)}"
    body = BytesIO()
    if confirmed:
        body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="confirm_compatibility"\r\n\r\ntrue\r\n'.encode())
    body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="legacy.tgz"\r\nContent-Type: application/gzip\r\n\r\n'.encode())
    body.write(archive)
    body.write(f"\r\n--{boundary}--\r\n".encode())
    req = Request(f"{BASE}/import_services", data=body.getvalue(), headers={
        "X-CSRFToken": csrf, "Content-Type": f"multipart/form-data; boundary={boundary}",
    })
    with browser.open(req, timeout=30) as response:
        return json.load(response)


def named_import(directory, *, confirmed=False):
    req = Request(f"{BASE}/rest/migrate/import", data=json.dumps({
        "name": directory,
        "import_export_types": APPLICATION_MODELS,
        "confirm_compatibility": confirmed,
    }).encode(), headers={"Authorization": f"Basic {ADMIN}", "Content-Type": "application/json"})
    with urlopen(req, timeout=30) as response:
        return json.load(response)


def alert(result):
    return isinstance(result, dict) and bool(result.get("alert")) and not result.get("compatibility_confirmation")


def success(result):
    return not isinstance(result, dict) or not (result.get("alert") or result.get("compatibility_confirmation"))


def verify_workflow(prefix, *, has_task):
    for name in (prefix, *(f"[{prefix}] {name}" for name in LEGACY_CHILDREN)):
        row = query("SELECT type, skip_value, run_method FROM service WHERE name=:name", name=name)
        assert len(row) == 1, name
        if name == prefix:
            assert row[0][0] == "workflow" and row[0][2] == "per_service_with_workflow_targets"
        else:
            assert row[0][0] == "python_snippet_service" and row[0][1] in ("True", "success"), name
            assert row[0][2] == "per_device", name
            assert query(
                "SELECT p.source_code FROM python_snippet_service p JOIN service s ON s.id=p.id "
                "WHERE s.name=:name", name=name,
            ) == [("pass",)], name
    edges = query(
        "SELECT e.name, s.name, d.name FROM workflow_edge e "
        "JOIN service s ON s.id=e.source_id JOIN service d ON d.id=e.destination_id "
        "WHERE e.name LIKE :prefix",
        prefix=f"{prefix} edge %",
    )
    assert len(edges) == 4, "Legacy workflow edges did not retain both endpoint references"
    assert any(e[1] == "[Shared] Start" for e in edges)
    assert any(e[2] == "[Shared] End" for e in edges)
    task = query(
        "SELECT t.id, t.is_active, s.name FROM task t JOIN service s ON s.id=t.service_id WHERE t.name=:name",
        name=f"{prefix} task",
    )
    if has_task:
        assert len(task) == 1 and not task[0][1] and task[0][2] == prefix
        request = Request(f"{SCHEDULER}/next_runtime/{task[0][0]}", headers={
            "X-eNMS-Scheduler-Token": environ["SCHEDULER_API_TOKEN"],
        })
        with urlopen(request, timeout=10) as response:
            assert json.load(response) == "Not Scheduled", "Imported task must not execute automatically"
    else:
        assert not task


def main():
    browser, csrf = open_web_session()
    unchanged = guard_snapshot()
    prior = counts()

    prefix = "Compatibility CI archived workflow"
    meta, candidate = fixture(prefix)
    archive_rows = {key: rows for key, rows in candidate.items() if key != "task"}
    original = as_archive(meta, archive_rows)
    warning = upload(browser, csrf, original)
    assert warning.get("compatibility_confirmation") is True and counts() == prior, "Preflight wrote data or missed warning"

    unknown = deepcopy(archive_rows)
    unknown["service"][1]["compatibility_ci_unsupported_field"] = "reject"
    assert alert(upload(browser, csrf, as_archive(meta, unknown), confirmed=True)) and counts() == prior

    dangling = deepcopy(archive_rows)
    dangling["workflow_edge"][-1]["destination"] = "Compatibility CI absent service"
    assert alert(upload(browser, csrf, as_archive(meta, dangling), confirmed=True)) and counts() == prior
    assert success(upload(browser, csrf, original, confirmed=True))
    verify_workflow(prefix, has_task=False)

    after_archive = counts()
    collision = deepcopy(archive_rows)
    collision["service"][0]["scoped_name"] = "This must never overwrite"
    assert alert(upload(browser, csrf, as_archive(meta, collision), confirmed=True))
    assert counts() == after_archive and query("SELECT scoped_name FROM service WHERE name=:name", name=prefix) == [(prefix,)]

    prefix = "Compatibility CI named migration"
    meta, candidate = fixture(prefix)
    with TemporaryDirectory(prefix="compatibility-ci-", dir=MIGRATIONS) as raw:
        folder = Path(raw)
        for name, data in {"metadata": meta, **candidate}.items():
            (folder / f"{name}.yaml").write_text(yaml.safe_dump(data))
        warning = named_import(folder.name)
        assert warning.get("compatibility_confirmation") is True and counts() == after_archive
        assert success(named_import(folder.name, confirmed=True))
        verify_workflow(prefix, has_task=True)
        after_named = counts()
        assert alert(named_import(folder.name, confirmed=True)) and counts() == after_named

    assert guard_snapshot() == unchanged, "Import changed built-ins, administrator credentials, or installation configuration"
    open_web_session()  # Initial credential still works after both imports.
    print("Cross-version preflight, confirmed imports, rollback/rejection, inactive task, and credential guards passed")


if __name__ == "__main__":
    main()
