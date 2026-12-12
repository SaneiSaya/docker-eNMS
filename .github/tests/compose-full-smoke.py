"""Runs inside the local application container in disposable full-stack CI."""
from base64 import b64encode
from datetime import datetime, timedelta
import json
from os import environ
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from sqlalchemy import create_engine, text

APP = "http://127.0.0.1:5000"
SCHEDULER = "http://enms-scheduler:8000"
NAME = "compose-smoke"
SECRET = environ["SCHEDULER_API_TOKEN"]
ADMIN = b64encode(f"admin:{environ['ENMS_ADMIN_PASSWORD']}".encode()).decode()
ENGINE = create_engine(environ["DATABASE_URL"], pool_pre_ping=True)


def call(base, path, *, payload=None, headers=None, expected=200, decode=True):
    headers = dict(headers or {})
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    try:
        with urlopen(Request(base + path, data=data, headers=headers), timeout=5) as resp:
            status, body = resp.status, resp.read()
    except HTTPError as exc:
        status, body = exc.code, b""
    assert status == expected, f"{path}: expected {expected}, got {status}"
    return json.loads(body) if decode else body


def app(path, *, payload=None, auth=ADMIN, expected=200):
    headers = {"Authorization": f"Basic {auth}"} if auth else {}
    return call(APP, f"/rest/{path}", payload=payload, headers=headers,
                expected=expected, decode=expected == 200)


def scheduler(path, *, payload=None, token=SECRET, expected=200):
    headers = {"X-eNMS-Scheduler-Token": token} if token else {}
    return call(SCHEDULER, path, payload=payload, headers=headers,
                expected=expected, decode=expected == 200)


def sql(statement, **params):
    with ENGINE.begin() as conn:
        return conn.execute(text(statement), params).scalar_one()


def eventually(condition, description, timeout=45):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if condition():
            return
        sleep(1)
    raise AssertionError(f"Timed out waiting for {description}")


def task_id(name):
    return sql("SELECT id FROM task WHERE name=:name", name=name)


def matching_runs(task, kind="Scheduler"):
    return sql(
        "SELECT COUNT(DISTINCT r.id) FROM `run` r JOIN `result` q ON q.run_id=r.id "
        "WHERE r.task_id=:task AND r.status='Completed' AND r.`trigger`=:kind AND q.success=1",
        task=task, kind=kind,
    )


def main(stage):
    login = call(APP, "/login", decode=False)
    assert b'name="username"' in login, "Application login form missing"
    # Normal auth-boundary checks, confined to this test stack.
    app("query/device", auth=None, expected=401)
    assert isinstance(app("query/device"), list), "Bootstrap administrator could not authenticate"
    scheduler("/healthz", token=None)
    scheduler("/next_runtime/compose-ci", token=None, expected=401)
    scheduler("/next_runtime/compose-ci", token="not-the-test-token", expected=401)
    assert scheduler("/next_runtime/compose-ci") == "Not Scheduled"

    if stage == "seed":
        # Generated default migration should seed the platform, not example inventory.
        assert sql("SELECT COUNT(*) FROM device") == 0, "Fresh database contains example devices"
        assert sql("SELECT COUNT(*) FROM `user` WHERE name='admin' AND is_admin=1") == 1

        service = app("instance/python_snippet_service", payload={
            "name": NAME, "scoped_name": NAME, "run_method": "once",
            "source_code": "save_result(True, {'compose_smoke': 'passed'})",
        })
        assert service.get("success") == [NAME], f"Fixture service was not created: {list(service)}"

        # Create inactive first; then use eNMS's own authenticated scheduler client
        # to schedule. This tests both directions, not an HTTP stub.
        job = {
            "name": NAME, "service": NAME, "last_scheduled_by": "admin",
            "scheduling_mode": "standard", "frequency": 4, "frequency_unit": "seconds",
            "start_date": (datetime.now() + timedelta(seconds=8)).strftime("%d/%m/%Y %H:%M:%S"),
            "initial_payload": {},
            "is_active": False,
        }
        result = app("instance/task", payload=job)
        assert result.get("success") == [NAME], f"Fixture task was not created: {list(result)}"
        task = task_id(NAME)
        app(f"run_task/{task}", payload={}, auth=None, expected=401)
        job["is_active"] = True
        result = app("instance/task", payload=job)
        assert result.get("success") == [NAME], "Could not activate recurring fixture"
        assert scheduler(f"/next_runtime/{task}") != "Not Scheduled", (
            "eNMS did not register the job through its authenticated scheduler client"
        )
        eventually(lambda: matching_runs(task) >= 2, "two successful scheduled REST task executions")

        # Pause the short interval and create a scheduled item due well after the
        # recreation window. This lets CI compare its original next-run time.
        job["is_active"] = False
        app("instance/task", payload=job)
        future = {
            **job, "name": NAME + "-persistent", "frequency": 0,
            "start_date": (datetime.now() + timedelta(hours=1)).strftime("%d/%m/%Y %H:%M:%S"),
            "is_active": True,
        }
        result = app("instance/task", payload=future)
        assert result.get("success") == [future["name"]], "Persistent fixture was not created"
        next_runtime = scheduler(f"/next_runtime/{task_id(future['name'])}")
        assert next_runtime != "Not Scheduled", "No future job was stored"
        print(json.dumps(next_runtime))
    elif stage == "recreate":
        # Populated DB and result data must remain intact after container recreation.
        recurring = task_id(NAME)
        assert matching_runs(recurring) >= 2
        future = task_id(NAME + "-persistent")
        print(json.dumps(scheduler(f"/next_runtime/{future}")))
    else:
        raise ValueError(f"Unexpected fixture stage {stage}")


if __name__ == "__main__":
    import sys
    main(sys.argv[1])
