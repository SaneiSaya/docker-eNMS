"""Read-only synthetic CI state checks. Never output credential values."""
from base64 import b64encode
from hashlib import pbkdf2_hmac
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


def fingerprint(data):
    # CI-only equality witness. A fresh job-local salt and expensive KDF
    # keep stored password hashes out of subprocess output and logs.
    salt = bytes.fromhex(environ['ENMS_CI_STATE_SALT'])
    if len(salt) != 32:
        raise ValueError('Invalid CI state comparison salt')
    return pbkdf2_hmac('sha256', data, salt, 600_000).hex()


def snapshot():
    engine = create_engine(environ["DATABASE_URL"])
    with engine.connect() as connection:
        row = connection.execute(text("SELECT password FROM `user` WHERE name='admin' AND is_admin=1")).one()
        if argv[1] == "credential":
            print(fingerprint(row.password.encode()))
            return
        assert engine.url.database == "/var/lib/enms/sqlite/application.db"
        state = {"admin": fingerprint(row.password.encode())}
        for table in ("user", "group", "service", "workflow_edge", "task", "pool", "credential"):
            state[table] = [tuple(r) for r in connection.execute(text(f"SELECT id, name FROM `{table}` ORDER BY id"))]
        assert connection.execute(text("PRAGMA integrity_check")).scalar_one() == "ok"
    print(fingerprint(dumps(state, sort_keys=True).encode()))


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
