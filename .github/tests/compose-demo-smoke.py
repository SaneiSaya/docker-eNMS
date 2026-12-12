"""Inspect a disposable eNMS installation. Never runs a demo service or task."""
from base64 import b64encode
from hashlib import sha256
from json import dump, dumps, load
from os import environ
from pathlib import Path
from sys import argv
from urllib.request import Request, urlopen

from sqlalchemy import create_engine, text

APP = "http://127.0.0.1:5000"
SCHEDULER = "http://enms-scheduler:8000"
ENGINE = create_engine(environ["DATABASE_URL"], pool_pre_ping=True)

DEVICES = ("Jackson",)
SERVICES = ("[Shared] Example Service (does nothing)",)
WORKFLOWS = ("(R) Configuration Properties Backup Services",)
POOLS = ("Datacenter San Francisco",)
TASKS = ("Configuration Poller", "Cluster Monitoring (admin)", "Scrapli RBAC scheduling (public)")
COLLISION = "Jackson"
EXISTING = "Compose demo non-colliding fixture"
RESERVED_ADDRESS = "192.0.2.42"

def request_app(path, *, payload=None, method="GET"):
    basic = b64encode(f"admin:{environ['ENMS_ADMIN_PASSWORD']}".encode()).decode()
    headers = {"Authorization": f"Basic {basic}"}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = dumps(payload).encode()
    with urlopen(Request(f"{APP}/rest/{path}", data=data, method=method, headers=headers), timeout=10) as response:
        return load(response)

def seed_device(name):
    result = request_app("instance/device", method="POST", payload={"name": name, "ip_address": RESERVED_ADDRESS})
    assert result.get("success") == [name], "Could not create the synthetic test inventory"

def verify_existing_device(name):
    assert one("SELECT d.ip_address FROM device d JOIN node n ON n.id=d.id WHERE n.name=:name", name=name) == RESERVED_ADDRESS

def rows(statement, **values):
    with ENGINE.connect() as connection:
        return [list(row) for row in connection.execute(text(statement), values)]

def one(statement, **values):
    return rows(statement, **values)[0][0]

def get(url, headers):
    with urlopen(Request(url, headers=headers), timeout=10) as response:
        return load(response)

def fingerprint(value):
    assert value, "Expected a configured key or password hash"
    return sha256(str(value).encode()).hexdigest()

def state():
    # The operator's generated administrator secret must still authenticate.
    assert isinstance(request_app("query/device"), list)
    users = rows("SELECT id, name, is_admin FROM `user` ORDER BY id")
    admin = one("SELECT password FROM `user` WHERE name='admin'")
    return {
        "users": users,
        "training_accounts": [
            [name, admin_role, auth, fingerprint(password)]
            for name, admin_role, auth, password in rows(
                "SELECT name, is_admin, authentication, password FROM `user` "
                "WHERE name IN ('readonly','nadmin','demo','ny') ORDER BY name"
            )
        ],
        "admin_hash": fingerprint(admin),
        "fernet_key": fingerprint(environ["FERNET_KEY"]),
        "application_key": fingerprint(environ["SECRET_KEY"]),
        "last_restart": rows("SELECT id, last_restart FROM server ORDER BY id"),
        "baseline_task": rows("SELECT id, name, is_active, service_id FROM task WHERE name='Cluster Monitoring'"),
        "baseline_service": rows("SELECT id, name, type FROM service WHERE name='cluster_monitoring'"),
    }

def check_demo(expected, *, check_device=True):
    # Representative upstream rows, not synthetic import data.
    if check_device:
        for name in DEVICES:
            assert one("SELECT COUNT(*) FROM device d JOIN node n ON n.id=d.id WHERE n.name=:name", name=name) == expected, ("device", name)
    for table, names in (("service", SERVICES), ("service", WORKFLOWS), ("pool", POOLS)):
        for name in names:
            assert one(f"SELECT COUNT(*) FROM {table} WHERE name=:name", name=name) == expected, (table, name)
    if expected:
        assert one("SELECT COUNT(*) FROM service WHERE type='workflow' AND name=:name", name=WORKFLOWS[0]) == 1
        assert all(one("SELECT disabled FROM service WHERE name=:name", name=name) for name in (*SERVICES, *WORKFLOWS))
        assert one("SELECT COUNT(*) FROM service") == 352
        assert one("SELECT COUNT(*) FROM service WHERE type='workflow'") == 84
        assert one(
            "SELECT COUNT(*) FROM workflow_edge WHERE workflow_id IS NOT NULL "
            "AND source_id IS NOT NULL AND destination_id IS NOT NULL"
        ) == 398
        assert one("SELECT COUNT(*) FROM network") == 15
        assert one("SELECT COUNT(*) FROM link") == 135
        from yaml import safe_load
        with Path("/opt/enms-demo/pool.yaml").open() as fixture:
            expected_pools = {row["name"] for row in safe_load(fixture)}
        actual_pools = {name for name, in rows("SELECT name FROM pool")}
        assert len(expected_pools) == 10 and expected_pools <= actual_pools, (
            "Demo pool coverage", expected_pools - actual_pools
        )
        assert {"All objects", "Devices only", "Links only"} <= actual_pools
        assert one("SELECT COUNT(*) FROM device") == 91 + int(
            bool(one("SELECT COUNT(*) FROM node WHERE name=:name", name=EXISTING))
        )
    for name in TASKS:
        task = rows("SELECT id, is_active, service_id FROM task WHERE name=:name", name=name)
        assert len(task) == expected, name
        if task:
            ident, active, service = task[0]
            assert not active and service is not None, name
            assert get(f"{SCHEDULER}/next_runtime/{ident}", {
                "X-eNMS-Scheduler-Token": environ["SCHEDULER_API_TOKEN"]
            }) == "Not Scheduled", name

def check_training_accounts(actual):
    accounts = actual.pop("training_accounts")
    assert {row[0] for row in accounts} == {"readonly", "nadmin", "demo", "ny"}
    assert all(not row[1] and row[2] == "database" for row in accounts)
    assert len(set(row[3] for row in accounts)) == 4
    assert all(row[3] != actual["admin_hash"] for row in accounts)
    names = {row[0] for row in accounts}
    actual["users"] = [row for row in actual["users"] if row[1] not in names]


def main(mode, snapshot):
    # This file exists inside the disposable app only; never print its contents.
    evidence = Path(snapshot)
    actual = state()
    if mode == "record-clean":
        assert one("SELECT COUNT(*) FROM device") == 0
        assert actual["baseline_task"] and actual["baseline_service"]
        check_demo(0)
        with evidence.open("x") as stream:
            dump(actual, stream)
    elif mode in ("verify-demo", "verify-collision", "verify-admission"):
        with evidence.open() as stream:
            before = load(stream)
        if mode == "verify-demo":
            check_training_accounts(actual)
            before.pop("training_accounts")
        assert actual == before, "Demo import modified users, keys, or baseline records"
        if mode == "verify-collision":
            verify_existing_device(COLLISION)
            assert one("SELECT COUNT(*) FROM device") == 1
            check_demo(0, check_device=False)
        else:
            verify_existing_device(EXISTING)
            check_demo(int(mode == "verify-demo"))
    elif mode == "seed-collision":
        seed_device(COLLISION)
    elif mode == "replace-collision-with-existing":
        request_app(f"instance/device/{COLLISION}", method="DELETE")
        assert one("SELECT COUNT(*) FROM device") == 0
        seed_device(EXISTING)
    elif mode == "verify-fresh-demo":
        check_training_accounts(actual)
        assert [user[1] for user in actual["users"]] == ["admin"], "Unexpected additional accounts"
        check_demo(1)
    else:
        raise SystemExit(f"Unknown fixture mode: {mode}")

if __name__ == "__main__":
    main(*argv[1:])
