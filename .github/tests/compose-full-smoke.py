"""Runs inside the local application container in disposable full-stack CI."""
from base64 import b64encode
from datetime import datetime, timedelta
import json
from os import environ
from secrets import token_hex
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


def call(base, path, *, method=None, payload=None, headers=None, expected=200, decode=True):
    headers = dict(headers or {})
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    try:
        with urlopen(Request(base + path, data=data, headers=headers, method=method), timeout=5) as resp:
            status, body = resp.status, resp.read()
    except HTTPError as exc:
        status, body = exc.code, exc.read()
    assert status == expected, f"{method or 'default'} {path}: expected {expected}, got {status}"
    if method == "HEAD":
        assert body == b"", f"{path}: HEAD sent a response body"
    return json.loads(body) if decode and method != "HEAD" else body


def app(path, *, method=None, payload=None, auth=ADMIN, expected=200):
    headers = {"Authorization": f"Basic {auth}"} if auth else {}
    return call(APP, f"/rest/{path}", method=method, payload=payload, headers=headers,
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
        "WHERE r.task_id=:task AND r.status='Completed' AND r.`trigger`=:kind AND r.success=1 AND q.success=1 AND q.device_id IS NULL",
        task=task, kind=kind,
    )


def main(stage):
    login = call(APP, "/login", decode=False)
    assert b'name="username"' in login, "Application login form missing"
    # Exercise actual Flask routing and RBAC in the disposable deployment.
    call(APP, "/login", method="HEAD", decode=False)
    for method in ("GET", "HEAD"):
        app("is_alive", method=method, auth=None)
        app("query/device", method=method, auth=None, expected=401)
        app("query/device", method=method)
        app("run_task/0", method=method, expected=404)
    assert isinstance(app("query/device"), list), "Bootstrap administrator could not authenticate"
    for method in ("PUT", "PATCH"):
        app("query/device", method=method, expected=405)
    call(APP, "/login", method="OPTIONS", decode=False)
    app("instance/task", method="POST", payload={}, auth=None, expected=401)
    scheduler("/healthz", token=None)
    scheduler("/next_runtime/compose-ci", token=None, expected=401)
    scheduler("/next_runtime/compose-ci", token="not-the-test-token", expected=401)
    assert scheduler("/next_runtime/compose-ci") == "Not Scheduled"

    if stage == "seed":
        # An authenticated user without an endpoint grant must not gain it via HEAD.
        limited_name, limited_password = "compose-head-limited", token_hex(32)
        limited = b64encode(f"{limited_name}:{limited_password}".encode()).decode()
        user_result = app("instance/user", payload={"name": limited_name, "password": limited_password})
        assert user_result.get("success") == [limited_name], "Could not create limited RBAC fixture"
        for method in ("GET", "HEAD"):
            app("query/device", method=method, auth=limited, expected=403)
        app("instance/task", method="POST", payload={}, auth=limited, expected=403)

        # Generated default migration should seed the platform, not example inventory.
        assert sql("SELECT COUNT(*) FROM device") == 0, "Fresh database contains example devices"
        assert sql("SELECT COUNT(*) FROM `user` WHERE name='admin' AND is_admin=1") == 1

        service = app("instance/python_snippet_service", payload={
            "name": NAME, "scoped_name": NAME, "run_method": "once",
            "source_code": "save_result(True, {'compose_smoke': 'passed'})",
        })
        assert service.get("success") == [NAME], f"Fixture service was not created: {list(service)}"

        # Verify the Run row agrees with its aggregate Result for both outcomes.
        failed_name = NAME + "-failed"
        failure = app("instance/python_snippet_service", payload={
            "name": failed_name, "scoped_name": failed_name, "run_method": "once",
            "source_code": "save_result(False, {'compose_smoke': 'failed'})",
        })
        assert failure.get("success") == [failed_name], "Failed fixture was not created"
        for service_name, expected_success in ((NAME, 1), (failed_name, 0)):
            response = app("run_service", payload={"name": service_name})
            runtime = response["runtime"]
            eventually(lambda: sql(
                "SELECT COUNT(*) FROM `run` r JOIN `result` q ON q.run_id=r.id "
                "WHERE r.runtime=:runtime AND r.task_id IS NULL AND r.status='Completed' "
                "AND r.success=:success AND q.success=:success AND q.device_id IS NULL",
                runtime=runtime, success=expected_success,
            ) == 1, f"persisted run outcome for {service_name}")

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
