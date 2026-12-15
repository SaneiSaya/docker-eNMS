"""Read-only synthetic CI state checks. Never output credential values."""
from base64 import b64encode
from hashlib import sha256
from json import dumps, load
from os import environ
from sys import argv
from urllib.request import Request, urlopen

from sqlalchemy import create_engine, text


def http(endpoint, data):
    authorization = b64encode(f"admin:{environ['ENMS_ADMIN_PASSWORD']}".encode()).decode()
    request = Request(f"http://127.0.0.1:5000/rest/{endpoint}", data=dumps(data).encode(),
                      headers={"Authorization": f"Basic {authorization}", "Content-Type": "application/json"})
    with urlopen(request, timeout=10) as response:
        return load(response)


def snapshot():
    engine = create_engine(environ["DATABASE_URL"])
    with engine.connect() as connection:
        row = connection.execute(text("SELECT password FROM `user` WHERE name='admin' AND is_admin=1")).one()
        if argv[1] == "credential":
            print(sha256(row.password.encode()).hexdigest())
            return
        assert engine.url.database == "/var/lib/enms/sqlite/application.db"
        state = {"admin": sha256(row.password.encode()).hexdigest()}
        for table in ("user", "group", "service", "workflow_edge", "task", "pool", "credential"):
            state[table] = [tuple(r) for r in connection.execute(text(f"SELECT id, name FROM `{table}` ORDER BY id"))]
        assert connection.execute(text("PRAGMA integrity_check")).scalar_one() == "ok"
    print(sha256(dumps(state, sort_keys=True).encode()).hexdigest())


if argv[1] == "login":
    result = http("migrate/import", {"import_mode": "environment", "name": "ci-nonexistent",
                                    "preflight_only": True, "import_export_types": ["user"]})
    assert result.get("alert") and result.get("compatibility_report"), result
elif argv[1] == "isolated":
    assert environ["ENMS_SQLITE_ACCEPTANCE"] == "1"
    assert environ["SCHEDULER_ACTIVE"] == "0"
    assert http("run_task/1", {}).get("error") == "Scheduled runs are not allowed on this server."
else:
    snapshot()
