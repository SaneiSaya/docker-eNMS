"""SQLite-to-MariaDB environment migration with disposable, inert CI fixtures only."""
from base64 import b64encode
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
from os import environ
from pathlib import Path
from secrets import token_hex
from shutil import copytree
from subprocess import run
from sys import argv, executable
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import yaml

BASE = "http://127.0.0.1:5000"
MIGRATIONS = Path.cwd() / "files/migrations"
MODELS = ["user", "group", "device", "service", "workflow_edge", "task", "credential", "pool"]
PREFIX = "CI full migration"
OWNER = f"{PREFIX} owner"
INCOMING_ADMIN = f"{PREFIX} pending admin"
BGP_FORM = "/configure_bgp_service_form"
GROUP = f"{PREFIX} group"
RENAMED_GROUP = f"{PREFIX} imported group"
DEVICE = f"{PREFIX} device"
POOL = f"{PREFIX} pool"
CREDENTIAL = f"{PREFIX} credential"
ROOT = f"{PREFIX} root"
CHILD = f"[{ROOT}] child"
LEAF = f"[{CHILD}] leaf"
SAME_LABEL = f"[{ROOT}] leaf"
CASE_LABEL = f"[{CHILD}] Leaf"
TASK = f"{PREFIX} schedule"
FIRST_EDGE = f"{PREFIX} edge 1"
LAST_EDGE = f"{PREFIX} edge 2"
RESOLUTIONS = {"group": {GROUP: RENAMED_GROUP}}


def export_from_sqlite(destination):
    # This branch runs in a subprocess with a fresh on-disk SQLite database,
    # disabled scheduler, separate app config, and synthetic credentials.
    from flask_login import login_user
    from eNMS.controller import controller
    from eNMS.database import db
    from eNMS.server import server
    from eNMS.variables import vs

    assert db.engine.dialect.name == "sqlite"
    assert not vs.scheduler_active
    assert vs.rbac["get_requests"].get(BGP_FORM) == "access"
    assert "configure_bgp_service" in vs.models and "configure_bgp_service" in vs.form_class
    vs.migration_path = str(destination.parent)
    with server.test_request_context("/"):
        admin = db.fetch("user", name="admin", rbac=None)
        login_user(admin)
        group = db.factory(
            "group", name=GROUP, rbac=None, description="Original SQLite group",
            service_access=["rbac_read", "rbac_run"], pages=["Services"],
            get_requests=["/service_table", "/workflow_form", "/settings_panel_form", BGP_FORM],
            post_requests=["/rest/create_pool"],
        )
        owner = db.factory("user", name=OWNER, password=token_hex(32), rbac=None)
        db.factory("user", name=INCOMING_ADMIN, password=token_hex(32), is_admin=True, rbac=None)
        device = db.factory("device", name=DEVICE, ip_address="192.0.2.17", rbac=None)
        device.owners = [owner]
        pool = db.factory("pool", name=POOL, manually_defined=True, rbac=None)
        pool.devices = [device]
        credential = db.factory(
            "credential", name=CREDENTIAL, username="disposable-fixture",
            password=token_hex(32), rbac=None,
        )
        credential.groups = [group]
        credential.device_pools = [pool]
        start = db.fetch("service", name="[Shared] Start", rbac=None)
        end = db.fetch("service", name="[Shared] End", rbac=None)
        root = db.factory("workflow", name=ROOT, scoped_name=ROOT, migration_import=True, rbac=None)
        child = db.factory("workflow", name=CHILD, scoped_name="child", migration_import=True, rbac=None)
        leaf = db.factory(
            "python_snippet_service", name=LEAF, scoped_name="leaf",
            source_code="pass", migration_import=True, rbac=None,
        )
        same_label = db.factory(
            "python_snippet_service", name=SAME_LABEL, scoped_name="leaf",
            source_code="pass", migration_import=True, rbac=None,
        )
        root.services = [start, child, same_label, end]
        case_neighbor = (
            db.factory("python_snippet_service", name=CASE_LABEL, scoped_name="Leaf",
                       source_code="pass", migration_import=True, rbac=None)
            if environ.get("ENMS_CI_SQLITE_DESTINATION") == "1" else None
        )
        extra = [case_neighbor] if case_neighbor else []
        child.services = [start, leaf, *extra, end]
        leaf.target_pools = [pool]
        for instance in (root, child, leaf, same_label, *extra):
            instance.creator = owner.name
            instance.owners = [owner]
            instance.rbac_read = [group]
            instance.rbac_edit = []
            instance.rbac_run = [group]
        db.session.flush()
        for name, workflow, source, target in (
            (FIRST_EDGE, root, start, child), (LAST_EDGE, child, leaf, end),
        ):
            edge = db.factory("workflow_edge", name=name, subtype="success", rbac=None)
            edge.workflow, edge.source, edge.destination = workflow, source, target
        task = db.factory(
            "task", name=TASK, description="Never run this fixture",
            is_active=True, frequency=15, frequency_unit="seconds",
            import_mechanism=True, rbac=None,
        )
        task.service, task.pools, task.owners, task.rbac_read = root, [pool], [owner], [group]
        task.devices = [device]
        task.creator = owner.name
        # Source admin membership deliberately differs from the destination.
        group.users = [owner, admin]
        db.session.commit()
        assert owner.password and credential.password and task.is_active

        # Native migration format derived from real SQLite rows, with a
        # legacy app version label. This is not a frozen upstream binary.
        vs.server_version = "4.6.0"
        controller.migration_export(
            name=destination.name, import_export_types=MODELS, export_private_properties=False,
        )


def verify_rollback(folder, review_token):
    # Inject a controlled ORM write failure during edge persistence, after
    # earlier models have flushed. No SQL trigger or side-effecting workload.
    from flask_login import login_user
    from sqlalchemy import event
    from eNMS.controller import controller
    from eNMS.database import db
    from eNMS.server import server
    from eNMS.variables import vs

    failures = []

    def fail_edge(*_):
        assert db.session.query(vs.models["service"]).filter_by(name=ROOT).first() is not None
        failures.append(True)
        raise RuntimeError("disposable CI workflow edge flush failure")

    with server.test_request_context("/"):
        login_user(db.fetch("user", name="admin", rbac=None))
        edge_model = vs.models["workflow_edge"]
        event.listen(edge_model, "before_insert", fail_edge)
        try:
            result = controller.migration_import(
                name=folder, import_export_types=MODELS, import_mode="environment",
                confirm_compatibility=True, conflict_resolutions=RESOLUTIONS,
                review_token=review_token,
            )
        finally:
            event.remove(edge_model, "before_insert", fail_edge)
        assert failures and result.get("alert"), "Did not reach the injected write failure"


def request(endpoint, body, *, authorize=True):
    headers = {"Content-Type": "application/json"}
    if authorize:
        credentials = b64encode(f"admin:{environ['ENMS_ADMIN_PASSWORD']}".encode()).decode()
        headers["Authorization"] = f"Basic {credentials}"
    req = Request(f"{BASE}{endpoint}", data=json.dumps(body).encode(), headers=headers)
    with urlopen(req, timeout=60) as response:
        return json.load(response)


def import_request(folder, **kwargs):
    return request("/rest/migrate/import", {
        "name": folder, "import_export_types": MODELS, "import_mode": "environment", **kwargs,
    })


def yaml_rows(path):
    # Use the same restricted YAML formats accepted by production imports,
    # without importing the application and opening a database connection.
    spec = spec_from_file_location("_migration_yaml", Path.cwd() / "eNMS/migration_yaml.py")
    loader = module_from_spec(spec)
    spec.loader.exec_module(loader)
    return {row["name"]: row for row in loader.load_migration_yaml(path.read_text())}


def full_test():
    from sqlalchemy import create_engine, text

    engine = create_engine(environ["DATABASE_URL"], pool_pre_ping=True)
    sqlite_destination = environ.get("ENMS_CI_SQLITE_DESTINATION") == "1"
    if sqlite_destination:
        assert engine.dialect.name == "sqlite"
        assert engine.url.database == "/var/lib/enms/sqlite/application.db"
    else:
        assert engine.dialect.name in ("mysql", "mariadb")

    def query(stmt, **parameters):
        with engine.connect() as conn:
            return [tuple(row) for row in conn.execute(text(stmt), parameters)]

    if not sqlite_destination:
        assert "MariaDB" in query("SELECT VERSION()")[0][0]

    def admin_snapshot():
        data = query("SELECT id, password, is_admin FROM `user` WHERE name='admin'")[0]
        memberships = query(
            "SELECT g.name FROM user_group_association a JOIN `group` g ON g.id=a.group_id "
            "WHERE a.user_id=:user_id ORDER BY g.name", user_id=data[0],
        )
        assert data[1] and data[2], "Destination admin not initialized"
        return data[0], sha256(data[1].encode()).hexdigest(), memberships

    def snapshot():
        return {
            table: query(
                "SELECT d.id, n.name FROM device d JOIN node n ON n.id=d.id ORDER BY d.id"
                if table == "device" else f"SELECT id, name FROM `{table}` ORDER BY id"
            )
            for table in MODELS
        }

    with TemporaryDirectory(prefix="environment-ci-", dir=MIGRATIONS) as staging, \
            TemporaryDirectory(prefix="environment-sqlite-ci-") as workdir:
        stage = Path(staging)
        source_setup = Path(workdir) / "setup"
        copytree(environ["SETUP_DIR"], source_setup)
        child_env = {
            **environ, "DATABASE_URL": f"sqlite:///{workdir}/source.sqlite3",
            "SETUP_DIR": str(source_setup), "ENMS_ADMIN_PASSWORD": token_hex(32),
            "SCHEDULER_ACTIVE": "0", "REDIS_ADDR": "",
        }
        # Isolate source-side filesystem state too. Retain only the package's
        # default baseline and paths necessary for model initialization.
        config = source_setup / "settings.json"
        settings = json.loads(config.read_text())
        source_files = Path(workdir) / "files"
        source_files.mkdir()
        copytree(MIGRATIONS / "default", source_files / "migrations/default")
        (source_files / "playbooks").mkdir()
        settings["paths"].update(files=str(source_files), migration="", playbooks="")
        config.write_text(json.dumps(settings))
        run([executable, str(Path(__file__).resolve()), "--source", str(stage)], env=child_env, check=True)
        assert (Path(workdir) / "source.sqlite3").is_file()

        # Isolate native export rows representing migrated workload. Leave
        # built-in workflow markers to resolve to destination built-ins.
        selected = {
            "user": {"admin", OWNER, INCOMING_ADMIN}, "group": {GROUP}, "device": {DEVICE}, "service": {ROOT, CHILD, LEAF, SAME_LABEL},
            "workflow_edge": {FIRST_EDGE, LAST_EDGE}, "task": {TASK}, "credential": {CREDENTIAL}, "pool": {POOL},
        }
        if sqlite_destination:
            selected["service"].add(CASE_LABEL)
        for model, expected in selected.items():
            path = stage / f"{model}.yaml"
            rows = {key: value for key, value in yaml_rows(path).items() if key in expected}
            assert set(rows) == expected, (model, rows.keys())
            if model in ("user", "credential"):
                assert all("password" not in row for row in rows.values()), model
            # Native exports keep Pool.tasks but omit inverse device/service
            # links. Exercise legacy/custom archives that also write those.
            if model == "device":
                rows[DEVICE]["tasks"] = [TASK]
            if model == "service":
                rows[ROOT]["tasks"] = [TASK]
            path.write_text(yaml.safe_dump(list(rows.values())))

        metadata_path = stage / "metadata.yaml"
        metadata_path.write_text("version: 4.6\n")
        service_path = stage / "service.yaml"
        original_services = service_path.read_text()

        # A real name collision must never select or overwrite a destination
        # object implicitly, even when the other rows are valid.
        fixture = request("/rest/instance/group", {
            "name": GROUP, "description": "Existing MariaDB group", "force_read_access": True,
        })
        assert fixture.get("success") == [GROUP], fixture
        existing_admin = admin_snapshot()
        existing_state = snapshot()
        try:
            request("/rest/migrate/import", {"import_mode": "environment", "preflight_only": True}, authorize=False)
        except HTTPError as exc:
            assert exc.code in (401, 403)
        else:
            raise AssertionError("Anonymous caller reached environment migration")

        portable = request("/rest/migrate/import", {
            "name": stage.name, "import_export_types": MODELS, "preflight_only": True,
        })
        assert portable.get("alert") and snapshot() == existing_state, portable

        blocked = import_request(stage.name, preflight_only=True)
        report = blocked["compatibility_report"]
        assert any(item["type"] == "destination_conflict" and item["destination_name"] == GROUP
                   for item in report["conflict_details"]), blocked
        assert report["source_application"] == "4.6" and report["target_application"] == "4.6.5"
        assert report["source_schema"] == "legacy"
        group_path = stage / "group.yaml"
        original_groups = group_path.read_text()
        group_rows = yaml.safe_load(original_groups)
        group_rows[0]["get_requests"].extend(["/custom_vendor_form", "/missing_read", 42])
        group_path.write_text(yaml.safe_dump(group_rows))
        permission_failure = import_request(stage.name, preflight_only=True, conflict_resolutions=RESOLUTIONS)
        assert permission_failure.get("alert") and not permission_failure.get("review_token"), permission_failure
        permission_report = permission_failure["compatibility_report"]
        details = permission_report["permission_details"]
        assert all(item["group"] == GROUP and item["row"] == 1 for item in details), details
        assert {(item["field"], item["permission"], item["status"]) for item in details} == {
            ("get_requests", "/settings_panel_form", "legacy_no_grant"),
            ("get_requests", "/custom_vendor_form", "unavailable"),
            ("get_requests", "/missing_read", "unavailable"),
            ("get_requests", None, "invalid_entry"),
            ("post_requests", "/rest/create_pool", "legacy_no_grant"),
        }, details
        assert snapshot() == existing_state
        group_path.write_text(original_groups)
        source = yaml.safe_load(original_services)
        leaf_row = next(row for row in source if row["name"] == LEAF)
        leaf_row["id"] = 105
        source.append({**leaf_row, "id": 106})
        service_path.write_text(yaml.safe_dump(source))
        duplicate = import_request(stage.name, preflight_only=True, conflict_resolutions=RESOLUTIONS)
        duplicate_report = duplicate["compatibility_report"]
        conflict = next(item for item in duplicate_report["conflict_details"] if item["type"] == "source_duplicate")
        assert conflict["name"] == LEAF and not conflict["actions"]
        assert {row["id"] for row in conflict["source_rows"]} == {105, 106}
        assert all(row["parents"] == [CHILD] for row in conflict["source_rows"])
        assert duplicate_report["source_application"] == "4.6" and duplicate_report["target_application"] == "4.6.5"
        assert not duplicate.get("review_token") and snapshot() == existing_state

        # Legacy SQLite admits exact case distinctions even in one workflow.
        # Verify whether this destination's real column compares them equal.
        collation = "" if sqlite_destination else query(
            "SELECT COLLATION_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() "
            "AND TABLE_NAME='service' AND COLUMN_NAME='name'"
        )[0][0]
        if collation.endswith("_ci"):
            source.pop()
            source.append({**leaf_row, "id": 107, "name": CASE_LABEL, "scoped_name": "Leaf", "target_pools": []})
            next(row for row in source if row["name"] == CHILD)["services"].append(CASE_LABEL)
            service_path.write_text(yaml.safe_dump(source))
            collision = import_request(stage.name, preflight_only=True, conflict_resolutions=RESOLUTIONS)
            detail = next(item for item in collision["compatibility_report"]["conflict_details"]
                          if item["type"] == "source_collation_conflict")
            assert {row["name"] for row in detail["source_rows"]} == {LEAF, CASE_LABEL}
            assert not collision.get("review_token")
            choices = {"group": RESOLUTIONS["group"], "service": {CASE_LABEL: "explicit replacement"}}
            resolved = import_request(stage.name, preflight_only=True, conflict_resolutions=choices)
            assert resolved.get("review_token"), resolved
            assert resolved["compatibility_report"]["renamed_objects"][-1]["from"] == CASE_LABEL
        service_path.write_text(original_services)

        edge_path = stage / "workflow_edge.yaml"
        backup_edges = edge_path.read_text()
        corrupt = {row["name"]: row for row in yaml.safe_load(backup_edges)}
        del corrupt[FIRST_EDGE]["workflow"]
        corrupt[LAST_EDGE]["workflow"] = CHILD.upper()
        corrupt[LAST_EDGE]["destination"] = "missing CI target"
        edge_path.write_text(yaml.safe_dump(list(corrupt.values())))
        blocked_edges = import_request(stage.name, preflight_only=True, conflict_resolutions=RESOLUTIONS)
        assert blocked_edges.get("alert") and not blocked_edges.get("review_token"), blocked_edges
        edges = blocked_edges["compatibility_report"]["workflow_edge_review"]
        assert edges["checked"] == 2
        evidence = {entry["name"]: entry for entry in edges["conflicts"]}
        assert set(evidence) == {FIRST_EDGE, LAST_EDGE}, evidence
        assert evidence[FIRST_EDGE]["references"]["source"]["value"] == "[Shared] Start"
        assert evidence[FIRST_EDGE]["problems"][0]["reason"] == "absent_reference"
        assert {(issue["field"], issue["reason"]) for issue in evidence[LAST_EDGE]["problems"]} == {
            ("workflow", "noncanonical_name"), ("destination", "missing_name"),
        }
        assert snapshot() == existing_state
        edge_path.write_text(backup_edges)

        # IDs in alternate archives are only portable when they identify
        # rows in the same export. Never resolve them against the target DB.
        source_with_ids = yaml.safe_load(original_services)
        next(row for row in source_with_ids if row["name"] == ROOT)["id"] = 9001
        next(row for row in source_with_ids if row["name"] == CHILD)["id"] = 9002
        service_path.write_text(yaml.safe_dump(source_with_ids))
        id_edges = {row["name"]: row for row in yaml.safe_load(backup_edges)}
        del id_edges[FIRST_EDGE]["workflow"]
        id_edges[FIRST_EDGE]["workflow_id"] = 9001
        id_edges[FIRST_EDGE]["destination"] = 9002
        edge_path.write_text(yaml.safe_dump(list(id_edges.values())))
        ids_preview = import_request(stage.name, preflight_only=True, conflict_resolutions=RESOLUTIONS)
        assert ids_preview.get("review_token"), ids_preview
        assert ids_preview["compatibility_report"]["workflow_edge_review"]["normalized"] == 1
        assert snapshot() == existing_state
        edge_path.write_text(backup_edges)
        service_path.write_text(original_services)
        metadata_path.unlink()
        unknown = import_request(stage.name, preflight_only=True, conflict_resolutions=RESOLUTIONS)
        # Do not apply a version-scoped retirement rule to unknown sources.
        assert unknown.get("alert") and not unknown.get("review_token"), unknown
        unknown_report = unknown["compatibility_report"]
        assert unknown_report["source_application"] == "unknown"
        assert unknown_report["target_application"] == "4.6.5"
        assert {(item["field"], item["permission"], item["status"])
                for item in unknown_report["permission_details"]} == {
            ("get_requests", "/settings_panel_form", "unavailable"),
            ("post_requests", "/rest/create_pool", "unavailable"),
        }
        assert snapshot() == existing_state
        # Metadata-less imports still work when the actual grants are portable.
        group_rows = yaml.safe_load(original_groups)
        group_rows[0]["get_requests"].remove("/settings_panel_form")
        group_rows[0]["post_requests"].remove("/rest/create_pool")
        group_path.write_text(yaml.safe_dump(group_rows))
        try:
            portable_unknown = import_request(stage.name, preflight_only=True, conflict_resolutions=RESOLUTIONS)
            assert portable_unknown.get("review_token"), portable_unknown
        finally:
            group_path.write_text(original_groups)
        metadata_path.write_text("version: 4.6\n")
        # Exercise the ID-backed edge through the real write path as well.
        edge_path.write_text(yaml.safe_dump(list(id_edges.values())))
        service_path.write_text(yaml.safe_dump(source_with_ids))
        # Preserve portable edges while explicitly excluding one verified SQLite orphan.
        orphan_name = PREFIX + " orphan"
        orphan = {"id": 55001, "name": orphan_name, "subtype": "success",
                  "workflow": None, "source": None, "destination": None}
        edge_rows = list(id_edges.values()) + [orphan]

        def write_orphan_fixture(rows):
            edge_path.write_text(yaml.safe_dump(rows))
            return {"archive_sha256": sha256(edge_path.read_bytes()).hexdigest(),
                    "edges": [{"row": len(rows), "id": orphan["id"], "name": orphan_name}]}

        orphan_manifest = write_orphan_fixture(edge_rows)
        unapproved = import_request(stage.name, preflight_only=True, conflict_resolutions=RESOLUTIONS)
        assert unapproved.get("alert") and not unapproved.get("review_token"), unapproved
        def evidence(manifest):
            directory = Path(environ.get("ENMS_MIGRATION_EVIDENCE_DIR", "/run/enms-migration-evidence"))
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            path = directory / (manifest["archive_sha256"] + ".json")
            path.write_text(json.dumps(manifest))
            path.chmod(0o600)
            return path

        denied = import_request(stage.name, preflight_only=True,
                                conflict_resolutions=RESOLUTIONS, verified_orphan_edges=orphan_manifest)
        assert denied.get("alert") and not denied.get("review_token"), denied
        wrong = {**orphan_manifest, "edges": [{**orphan_manifest["edges"][0], "id": 55002}]}
        # Names must match positive exported IDs; the server-side file does not waive this.
        evidence(wrong)
        denied = import_request(stage.name, preflight_only=True, conflict_resolutions=RESOLUTIONS)
        assert denied.get("alert") and not denied.get("review_token"), denied
        linked_manifest = write_orphan_fixture(edge_rows[:-1] + [{**orphan, "workflow": ROOT}])
        evidence(linked_manifest)
        denied = import_request(stage.name, preflight_only=True, conflict_resolutions=RESOLUTIONS)
        assert denied.get("alert") and not denied.get("review_token"), denied
        orphan_manifest = write_orphan_fixture(edge_rows)
        evidence_path = evidence(orphan_manifest)
        assert snapshot() == existing_state
        task_path = stage / "task.yaml"
        task_bytes = task_path.read_bytes()
        task_path.unlink()
        try:
            without_tasks = [model for model in MODELS if model != "task"]
            opts = dict(preflight_only=True, conflict_resolutions=RESOLUTIONS)
            missing = import_request(stage.name, **opts)
            assert missing.get("alert") and not missing.get("review_token"), missing
            subset = import_request(stage.name, import_export_types=without_tasks, **opts)
            assert subset.get("review_token") and not subset.get("alert"), (subset.get("alert"), subset.get("compatibility_report", {}).get("missing_dependencies"))
            omitted = subset["compatibility_report"]["omitted_task_associations"]
            assert {(x["model"], x["name"], x["task"], x["reason"]) for x in omitted} == {
                (model, name, TASK, "tasks_not_selected")
                for model, name in (("device", DEVICE), ("pool", POOL), ("service", ROOT))
            }, omitted
            assert all(x["field"] == "tasks" and x["row"] > 0 for x in omitted)
            retained = subset["compatibility_report"]["workflow_edge_review"]
            assert retained["checked"] == 3 and retained["retained"] == 2 and len(retained["excluded"]) == 1
            assert snapshot() == existing_state
        finally:
            task_path.write_bytes(task_bytes)

        preview = import_request(stage.name, preflight_only=True, conflict_resolutions=RESOLUTIONS)
        assert not preview.get("alert"), preview
        assert preview["compatibility_report"]["omitted_task_associations"] == []
        edges = preview["compatibility_report"]["workflow_edge_review"]
        assert edges["checked"] == 3 and edges["retained"] == 2, edges
        assert edges["excluded"] == [{**orphan_manifest["edges"][0],
                                      "reason": "null_workflow_source_destination"}], edges
        report = preview["compatibility_report"]
        assert report["privileged_users"] == [{"name": INCOMING_ADMIN, "authentication": "database"}]
        assert BGP_FORM in next(policy for policy in report["group_policies"]
                                if policy["name"] == RENAMED_GROUP)["permissions"]["get_requests"]
        review = preview.get("review_token") or preview["compatibility_report"].get("review_token")
        assert review and snapshot() == existing_state, "Preflight wrote rows or omitted its review token"
        changed_policy = import_request(stage.name, confirm_compatibility=True, review_token=review,
                                        credential_policy="restore", conflict_resolutions=RESOLUTIONS)
        assert changed_policy.get("alert") and snapshot() == existing_state

        rejected = import_request(stage.name, confirm_compatibility=True, review_token="invalid",
                                  conflict_resolutions=RESOLUTIONS)
        assert rejected.get("alert") or rejected.get("compatibility_confirmation"), rejected
        assert snapshot() == existing_state
        # Change raw bytes without changing the semantic YAML; the signed review must not survive.
        reviewed_yaml = edge_path.read_bytes()
        edge_path.write_bytes(reviewed_yaml + b"\n# archive changed after review\n")
        rewritten_manifest = {**orphan_manifest, "archive_sha256": sha256(edge_path.read_bytes()).hexdigest()}
        rewritten_evidence = evidence(rewritten_manifest)
        stale = import_request(stage.name, confirm_compatibility=True, review_token=review,
                               conflict_resolutions=RESOLUTIONS)
        assert (stale.get("alert") or stale.get("compatibility_confirmation")) and snapshot() == existing_state
        rewritten_evidence.unlink()
        edge_path.write_bytes(reviewed_yaml)
        run([executable, str(Path(__file__).resolve()), "--rollback", stage.name],
            env=environ, input=review, text=True, check=True)
        assert snapshot() == existing_state and admin_snapshot() == existing_admin
        preview = import_request(stage.name, preflight_only=True, conflict_resolutions=RESOLUTIONS)
        review = preview.get("review_token") or preview["compatibility_report"].get("review_token")
        assert review, preview
        approved = import_request(stage.name, confirm_compatibility=True, review_token=review,
                                  conflict_resolutions=RESOLUTIONS)
        assert not approved.get("alert") and not approved.get("compatibility_confirmation"), approved
        exclusion_audit = query("SELECT content FROM changelog WHERE content LIKE :message",
                                message="%excluded workflow edge row 3, source ID 55001%")
        evidence_path.unlink()
        assert len(exclusion_audit) == 1 and orphan_name in exclusion_audit[0][0], exclusion_audit
        assert admin_snapshot() == existing_admin
        assert query("SELECT description, force_read_access FROM `group` WHERE name=:name", name=GROUP) == [
            ("Existing MariaDB group", 1),
        ]

        # Compare backend-neutral, named relationships independently of PKs.
        migrated = f"{stage.name}-destination"
        try:
            request("/rest/migrate/export", {
                "name": migrated, "import_export_types": MODELS, "export_private_properties": False,
            })
            def read(model):
                return yaml_rows(MIGRATIONS / migrated / f"{model}.yaml")

            new_group = read("group")[RENAMED_GROUP]
            assert new_group["users"] == [OWNER], new_group["users"]
            assert set(new_group["service_access"]) == {"rbac_read", "rbac_run"}
            assert new_group["pages"] == ["Services"]
            assert set(new_group["get_requests"]) == {"/service_table", "/workflow_form", BGP_FORM}
            pending = read("user")[INCOMING_ADMIN]
            assert pending["is_admin"] is True and pending["authentication"] == "migration:database"
            pending_password = query("SELECT password FROM `user` WHERE name=:name", name=INCOMING_ADMIN)
            assert len(pending_password) == 1 and pending_password[0][0] in (None, "")
            assert new_group["post_requests"] == []
            assert not read("user")[OWNER]["is_admin"]
            assert read("user")[OWNER]["authentication"] == "migration:database"
            passwords = query("SELECT password FROM `user` WHERE name=:name", name=OWNER)
            assert len(passwords) == 1 and passwords[0][0] in (None, ""), "A historical user password was restored"

            for name in (ROOT, CHILD, LEAF, SAME_LABEL, *([CASE_LABEL] if sqlite_destination else [])):
                service = read("service")[name]
                assert service["creator"] == OWNER
                assert service["owners"] == [OWNER]
                assert service["rbac_read"] == [RENAMED_GROUP]
                assert not service["rbac_edit"]
                assert service["rbac_run"] == [RENAMED_GROUP]
            assert set(read("service")[ROOT]["services"]) == {"[Shared] Start", CHILD, SAME_LABEL, "[Shared] End"}
            child_members = {"[Shared] Start", LEAF, "[Shared] End"}
            if sqlite_destination:
                child_members.add(CASE_LABEL)
                assert read("service")[CASE_LABEL]["scoped_name"] == "Leaf"
            assert set(read("service")[CHILD]["services"]) == child_members
            assert read("service")[LEAF]["source_code"] == "pass"
            assert read("service")[LEAF]["target_pools"] == [POOL]
            assert read("device")[DEVICE]["owners"] == [OWNER]
            assert read("pool")[POOL]["devices"] == [DEVICE]
            assert orphan_name not in read("workflow_edge")
            assert not query("SELECT id FROM workflow_edge WHERE name=:name", name=orphan_name)
            for name, workflow, source, destination in (
                (FIRST_EDGE, ROOT, "[Shared] Start", CHILD), (LAST_EDGE, CHILD, LEAF, "[Shared] End"),
            ):
                edge = read("workflow_edge")[name]
                assert (edge["workflow"], edge["source"], edge["destination"]) == (workflow, source, destination)
            credential = read("credential")[CREDENTIAL]
            assert credential["groups"] == [RENAMED_GROUP] and credential["device_pools"] == [POOL]
            assert credential["username"] == "disposable-fixture" and "password" not in credential
            assert read("task")[TASK]["service"] == ROOT and read("task")[TASK]["pools"] == [POOL]
            assert read("task")[TASK]["devices"] == [DEVICE]
        finally:
            from shutil import rmtree
            rmtree(MIGRATIONS / migrated, ignore_errors=True)

        run([executable, str(Path(__file__).resolve()), "--pending-admin"], env=environ, check=True)

        stored = query("SELECT password FROM credential WHERE name=:name", name=CREDENTIAL)
        assert stored and not stored[0][0], "Definitions-only import unexpectedly restored a secret"
        stored_task = query("SELECT id, is_active FROM task WHERE name=:name", name=TASK)
        assert stored_task and not stored_task[0][1]
        req = Request(f"http://enms-scheduler:8000/next_runtime/{stored_task[0][0]}", headers={
            "X-eNMS-Scheduler-Token": environ["SCHEDULER_API_TOKEN"],
        })
        with urlopen(req, timeout=10) as response:
            assert json.load(response) == "Not Scheduled", "Imported task reached the scheduler"
        # Exercise an actual Apply without task.yaml, with an already existing task
        # of the same name. See that its existing pool remains the only association.
        with TemporaryDirectory(prefix="optional-schedules-", dir=MIGRATIONS) as folder:
            path = Path(folder)
            (path / "metadata.yaml").write_text("version: 4.6\n")
            pool_name, device_name = f"{POOL} no tasks", f"{DEVICE} no tasks"
            (path / "device.yaml").write_text(yaml.safe_dump([
                {"type": "device", "name": device_name, "owners": ["admin"]},
            ]))
            (path / "pool.yaml").write_text(yaml.safe_dump([
                {"type": "pool", "name": pool_name, "manually_defined": True,
                 "device_name": "fixture filter", "devices": [device_name],
                 "owners": ["admin"], "tasks": [TASK, "Omitted fixture with no destination task"]},
            ]))
            opts = dict(import_export_types=["device", "pool"])
            before = snapshot()
            review = import_request(path.name, preflight_only=True, **opts)
            assert review.get("review_token") and snapshot() == before, review
            omitted = review["compatibility_report"]["omitted_task_associations"]
            assert {x["task"] for x in omitted} == {TASK, "Omitted fixture with no destination task"}
            result = import_request(path.name, confirm_compatibility=True,
                                    review_token=review["review_token"], **opts)
            assert result.get("applied") and not result.get("alert"), result
            output = path.name + "-destination"
            try:
                request("/rest/migrate/export", {
        "name": output, "import_export_types": ["pool", "task"], "export_private_properties": False,
    })
                stored_pool = yaml_rows(MIGRATIONS / output / "pool.yaml")[pool_name]
                assert stored_pool["devices"] == [device_name] and stored_pool["owners"] == ["admin"]
                assert stored_pool["device_name"] == "fixture filter" and not stored_pool.get("tasks")
                after_tasks = yaml_rows(MIGRATIONS / output / "task.yaml")
                assert after_tasks[TASK]["pools"] == [POOL]
                assert "Omitted fixture with no destination task" not in after_tasks
            finally:
                rmtree(MIGRATIONS / output, ignore_errors=True)
            audit = query("SELECT content FROM changelog WHERE content LIKE :message",
                          message="%Full environment migration omitted task association:%")
            assert len(audit) == 2 and all(pool_name in entry[0] for entry in audit), audit

    destination = "SQLite" if sqlite_destination else "MariaDB"
    print(f"SQLite-to-{destination} import preserved named topology, RBAC and destination admin; task remains inactive.")


def verify_pending_admin():
    from contextlib import ExitStack
    from unittest.mock import patch

    from eNMS.environment import env
    from eNMS.server import server
    from eNMS.variables import vs

    with server.test_request_context("/login"), ExitStack() as stack:
        denied = AssertionError("A pending migration account reached a credential provider")
        stack.enter_context(patch.object(env, "get_password", side_effect=denied))
        methods = vs.settings["authentication"]["methods"]
        for method in methods:
            if method != "database":
                stack.enter_context(patch.object(
                    vs.custom, f"{method}_authentication", side_effect=denied, create=True,
                ))
        assert server.login_manager._user_callback("admin").is_admin
        assert server.login_manager._user_callback(INCOMING_ADMIN) is None
        credentials = {"username": INCOMING_ADMIN, "password": "disposable-fixture"}
        assert not env.authenticate_user(**credentials)
        for method in methods:
            assert not env.authenticate_user(**credentials, authentication_method=method)

    # Verify the live disposable app also denies the imported admin via REST.
    encoded = b64encode(f"{INCOMING_ADMIN}:disposable-fixture".encode()).decode()
    try:
        urlopen(Request(f"{BASE}/rest/workers", headers={"Authorization": f"Basic {encoded}"}), timeout=10)
    except HTTPError as exc:
        assert exc.code == 401, exc
    else:
        raise AssertionError("Pending migration administrator authenticated via REST")


if __name__ == "__main__":
    if len(argv) == 3 and argv[1] == "--source":
        export_from_sqlite(Path(argv[2]))
    else:
        assert environ.get("ENMS_FULL_MIGRATION_CI") == "1", "Use a disposable CI stack"
        if len(argv) == 3 and argv[1] == "--rollback":
            verify_rollback(argv[2], input())
        elif len(argv) == 2 and argv[1] == "--pending-admin":
            verify_pending_admin()
        else:
            full_test()
