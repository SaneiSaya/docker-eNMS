"""Disposable Compose regression for guarded imports from the genuine bundled 4.5 export.

Project must be a clean, isolated CI instance. This script imports only sanitized,
inert fixtures. It never starts a workflow, runs a service, or targets a device.
"""
from base64 import b64encode
from copy import deepcopy
from functools import lru_cache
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


@lru_cache
def migration_yaml_loader():
    spec = spec_from_file_location("_fixture_migration_yaml", "/eNMS/eNMS/migration_yaml.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.load_migration_yaml


def legacy_yaml(path):
    return migration_yaml_loader()(path.read_text())


@lru_cache
def legacy_services():
    return {row["name"]: row for row in legacy_yaml(MIGRATIONS / "examples" / "service.yaml")}


def fixture(prefix):
    """Read 4.5 metadata and the topology of the upstream Basic Superworkflow.

    Whitelist only the needed properties; rename to avoid touching upstream/demo
    records, replace code with a no-op, and use no devices, secrets, or accounts.
    """
    example = MIGRATIONS / "examples"
    metadata = yaml.safe_load((example / "metadata.yaml").read_text())
    assert str(metadata["version"]) == "4.5"
    table = legacy_services()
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
    for legacy_edge in legacy_yaml(example / "workflow_edge.yaml"):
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
    with browser.open(req, timeout=60) as response:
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


def standalone_fixture(prefix):
    source = legacy_services()[f"[{LEGACY_WORKFLOW}] {LEGACY_CHILDREN[0]}"]
    assert source["type"] == "python_snippet_service"
    metadata = yaml.safe_load((MIGRATIONS / "examples" / "metadata.yaml").read_text())
    row = {
        "name": prefix, "scoped_name": prefix, "type": source["type"],
        "run_method": source["run_method"], "shared": False,
        "skip_value": "True", "source_code": "pass",
    }
    return {**metadata, "service": prefix}, {"service": [row], "workflow_edge": []}


def nested_fixture(prefix):
    # Exact upstream nested topology; credentials, targets and code are not copied.
    original = "Functions: get_result and get_var"
    child = f"[{original}] Subworkflow"
    table = legacy_services()
    names = {original: prefix}
    for old in (original, child):
        for item in [old, *table[old]["services"]]:
            if item not in BUILTINS:
                assert original in item, item
                names[item] = item.replace(original, prefix, 1)
    service_rows = []
    for old, new in names.items():
        source = table[old]
        row = {key: source[key] for key in ("type", "run_method", "shared", "skip_value")}
        row.update(name=new, scoped_name=new if old == original else source["scoped_name"])
        if row["type"] == "workflow":
            row["services"] = [name if name in BUILTINS else names[name] for name in source["services"]]
        else:
            assert row["type"] == "python_snippet_service", row["type"]
            row["source_code"] = "pass"
        service_rows.append(row)

    edge_rows = []
    for source in legacy_yaml(MIGRATIONS / "examples" / "workflow_edge.yaml"):
        if source["workflow"] not in (original, child):
            continue
        row = {key: source[key] for key in ("type", "subtype", "label")}
        row.update(name=f"{prefix} edge {len(edge_rows) + 1}", workflow=names[source["workflow"]])
        for endpoint in ("source", "destination"):
            value = source[endpoint]
            row[endpoint] = value if value in BUILTINS else names[value]
        edge_rows.append(row)
    assert len(service_rows) == 7 and len(edge_rows) == 8, "Upstream nested fixture shape changed"
    # Explicit newer app version paired with a still-supported bundle schema.
    metadata = {"version": "5.1.0", "schema_version": 1, "service": prefix}
    return metadata, {"service": service_rows, "workflow_edge": edge_rows}


def report_shape(result):
    assert isinstance(result, dict), type(result)
    report = result["compatibility_report"]
    keys = {
        "source_application", "target_application", "source_schema", "target_schema",
        "warnings", "transformations", "conflicts", "unsupported", "missing_dependencies",
    }
    assert keys <= report.keys(), "Compatibility report did not carry all classifications"
    return report


def exercise_additional_archives(browser, csrf):
    prefix = "Compatibility CI legacy standalone"
    metadata, rows = standalone_fixture(prefix)
    original = as_archive(metadata, rows)
    before = counts()
    warning = upload(browser, csrf, original)
    assert warning.get("compatibility_confirmation") is True and counts() == before
    confirmed = upload(browser, csrf, original, confirmed=True)
    assert success(confirmed), confirmed
    assert query(
        "SELECT s.type, s.run_method, p.source_code FROM service s "
        "JOIN python_snippet_service p ON p.id=s.id WHERE s.name=:name", name=prefix,
    ) == [("python_snippet_service", "per_device", "pass")]

    print("Legacy standalone service round-tripped.", flush=True)
    prefix = "Compatibility CI newer nested workflow"
    metadata, rows = nested_fixture(prefix)
    before = counts()
    future_schema = {**metadata, "schema_version": 999}
    review = upload(browser, csrf, as_archive(future_schema, rows))
    assert review.get("compatibility_confirmation") is True and counts() == before
    assert report_shape(review)["source_schema"] == 999
    incompatible = deepcopy(rows)
    incompatible["service"][0]["type"] = "unavailable_ci_fixture"
    unsupported = upload(browser, csrf, as_archive(future_schema, incompatible), confirmed=True)
    assert alert(unsupported) and counts() == before
    assert unsupported["compatibility_report"]["unsupported"], "Unsupported model lacked a diagnostic"

    print("Newer schema and unsupported model preflight checks completed without writes.", flush=True)
    original = as_archive(metadata, rows)
    warning = upload(browser, csrf, original)
    assert warning.get("compatibility_confirmation") is True and counts() == before, warning
    report = report_shape(warning)
    assert str(report["source_application"]) == "5.1.0" and str(report["target_application"]).startswith("4.6.")
    assert str(report["source_schema"]) == str(report["target_schema"]) == "1"
    assert report["warnings"] and not any(report[key] for key in ("conflicts", "unsupported", "missing_dependencies"))
    assert success(upload(browser, csrf, original, confirmed=True))
    actual_edges = query(
        "SELECT s.name, COUNT(*) FROM workflow_edge e JOIN service s ON s.id=e.workflow_id "
        "WHERE e.name LIKE :prefix GROUP BY s.name",
        prefix=f"{prefix} edge %",
    )
    assert dict(actual_edges) == {prefix: 6, f"[{prefix}] Subworkflow": 2}
    assert query("SELECT COUNT(*) FROM service WHERE name=:name AND type='python_snippet_service'",
                 name=f"[[{prefix}] Subworkflow] Subservice") == [(1,)]


ARCHIVED_USER = "compat-ci historical owner"
ARCHIVED_GROUP = "compat-ci retired automation group"
EXISTING_GROUP = "compat-ci unrelated existing group"


def seed_existing_group():
    req = Request(f"{BASE}/rest/instance/group", data=json.dumps({"name": EXISTING_GROUP}).encode(), headers={
        "Authorization": f"Basic {ADMIN}", "Content-Type": "application/json",
    })
    with urlopen(req, timeout=10) as response:
        result = json.load(response)
    assert result.get("success") == [EXISTING_GROUP], result


def audit_cursor():
    return query("SELECT COALESCE(MAX(id), 0) FROM changelog")[0][0]


def import_audits(after):
    return query(
        "SELECT user, severity, content FROM changelog WHERE id>:after "
        "AND (content LIKE 'Automation import succeeded%' OR content LIKE 'Automation import failed%') "
        "ORDER BY id",
        after=after,
    )


def account_and_group_ids():
    return (
        query("SELECT id, name, is_admin FROM `user` ORDER BY id"),
        query("SELECT id, name FROM `group` ORDER BY id"),
    )


def set_legacy_access(row, *, source_owner):
    if source_owner:
        row.update(creator=ARCHIVED_USER, owners=[ARCHIVED_USER])
    else:
        row.pop("creator", None)
        row.pop("owners", None)
    row.update(rbac_read=[ARCHIVED_GROUP, EXISTING_GROUP], rbac_edit=[ARCHIVED_GROUP])
    if row["type"] != "task":
        row["rbac_run"] = [ARCHIVED_GROUP, EXISTING_GROUP]


def verify_imported_owner(model, names):
    # The assertion names are fixture constants; no table names come from an archive.
    assert model in ("service", "task")
    for name in names:
        assert query(f"SELECT creator FROM {model} WHERE name=:name", name=name) == [("admin",)], name
        owners = query(
            f"SELECT u.name FROM {model}_owner_association a "
            f"JOIN {model} obj ON obj.id=a.{model}_id JOIN `user` u ON u.id=a.user_id "
            "WHERE obj.name=:name",
            name=name,
        )
        assert owners == [("admin",)], (name, owners)
        for grant in (("read", "edit", "run") if model == "service" else ("read", "edit")):
            rows = query(
                f"SELECT COUNT(*) FROM {model}_rbac_{grant}_association a "
                f"JOIN {model} obj ON obj.id=a.{model}_id WHERE obj.name=:name",
                name=name,
            )
            assert rows == [(0,)], (name, grant)


def exercise_ownership_and_audit(browser, csrf):
    seed_existing_group()
    accounts = account_and_group_ids()
    prefix = "Compatibility CI reowned nested workflow"
    metadata, rows = nested_fixture(prefix)
    for position, row in enumerate(rows["service"]):
        set_legacy_access(row, source_owner=position % 2 == 1)
    archive = as_archive(metadata, rows)
    before = counts()
    cursor = audit_cursor()

    preview = upload(browser, csrf, archive)
    report = report_shape(preview)
    assert preview.get("compatibility_confirmation") is True and counts() == before
    assert account_and_group_ids() == accounts and not import_audits(cursor)
    assert {"name": ARCHIVED_GROUP, "permissions": "review_source"} in report["group_setup"]
    assert all(group.get("name") != EXISTING_GROUP for group in report["group_setup"])

    rejected = deepcopy(rows)
    rejected["workflow_edge"][-1]["destination"] = "compat-ci required execution service missing"
    failure = upload(browser, csrf, as_archive(metadata, rejected), confirmed=True)
    diagnostics = report_shape(failure)
    assert alert(failure) and diagnostics["missing_dependencies"], failure
    assert counts() == before and account_and_group_ids() == accounts
    audits = import_audits(cursor)
    assert len(audits) == 1 and audits[0][:2] == ("admin", "warning"), audits
    assert audits[0][2].startswith("Automation import failed") and ARCHIVED_GROUP in audits[0][2]

    committed = upload(browser, csrf, archive, confirmed=True)
    assert success(committed), committed
    final = report_shape(committed)
    ownership = final["ownership_reassignment"]
    assert ownership["owner"] == "admin" and ownership["services"] == len(rows["service"]), ownership
    assert ownership["tasks"] == 0
    assert {"object": rows["service"][1]["name"], "creator": ARCHIVED_USER} in ownership["original_creators"]
    assert {"name": ARCHIVED_GROUP, "missing": True} in ownership["historical_groups"]
    assert {"name": EXISTING_GROUP, "missing": False} in ownership["historical_groups"]
    assert {"group": ARCHIVED_GROUP, "object": prefix, "permission": "edit"} in ownership["historical_grants"]
    assert "owner" in json.dumps(final["transformations"]).lower()
    assert ARCHIVED_GROUP in json.dumps(final["warnings"])
    verify_imported_owner("service", [row["name"] for row in rows["service"]])
    audits = import_audits(cursor)
    assert len(audits) == 2 and audits[1][:2] == ("admin", "info"), audits
    assert audits[1][2].startswith("Automation import succeeded") and ARCHIVED_GROUP in audits[1][2]
    assert account_and_group_ids() == accounts, "Archived accounts/groups changed the target installation"
    print("Ownership, group review, required execution dependencies, and importer audit events passed.", flush=True)


def main():
    browser, csrf = open_web_session()
    unchanged = guard_snapshot()
    prior = counts()

    prefix = "Compatibility CI archived workflow"
    meta, candidate = fixture(prefix)
    archive_rows = {key: rows for key, rows in candidate.items() if key != "task"}
    original = as_archive(meta, archive_rows)
    warning = upload(browser, csrf, original)
    assert warning.get("compatibility_confirmation") is True and counts() == prior, ("Preflight wrote data or missed warning", warning, counts(), prior)

    assert alert(upload(browser, csrf, b"not a service archive", confirmed=True)) and counts() == prior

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
    set_legacy_access(candidate["task"][0], source_owner=True)
    with TemporaryDirectory(prefix="compatibility-ci-", dir=MIGRATIONS) as raw:
        folder = Path(raw)
        for name, data in {"metadata": meta, **candidate}.items():
            (folder / f"{name}.yaml").write_text(yaml.safe_dump(data))
        warning = named_import(folder.name)
        assert warning.get("compatibility_confirmation") is True and counts() == after_archive, warning
        confirmed = named_import(folder.name, confirmed=True)
        assert success(confirmed), confirmed
        verify_workflow(prefix, has_task=True)
        verify_imported_owner("task", [candidate["task"][0]["name"]])
        owners = report_shape(confirmed)["ownership_reassignment"]
        assert owners["owner"] == "admin" and owners["tasks"] == 1, owners
        after_named = counts()
        assert alert(named_import(folder.name, confirmed=True)) and counts() == after_named

    exercise_additional_archives(browser, csrf)
    exercise_ownership_and_audit(browser, csrf)
    assert guard_snapshot() == unchanged, "Import changed built-ins, administrator credentials, or installation configuration"
    open_web_session()  # Initial credential still works after both imports.
    print("Standalone, nested, and workload imports; supported/unsupported schema checks; inactive tasks and credential guards passed")


if __name__ == "__main__":
    main()
