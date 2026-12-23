"""Check real watchdog registration and persistence in disposable Compose CI."""

from os import environ
from pathlib import Path
from sys import argv
from time import monotonic, sleep

from sqlalchemy import create_engine, text


ROOT = Path("/eNMS/files")
FIXTURE = ROOT / "ci-files-manager"
NESTED = FIXTURE / "nested"
ORIGINAL = FIXTURE / "before.txt"
RENAMED = FIXTURE / "after.txt"
PERSISTED = NESTED / "persisted.txt"
ENGINE = create_engine(environ["DATABASE_URL"], pool_pre_ping=True)


def record(path):
    with ENGINE.connect() as connection:
        return connection.execute(
            text("SELECT id, status FROM file WHERE path = :path"),
            {"path": "/" + path.relative_to(ROOT).as_posix()},
        ).one_or_none()


def wait_for(path, predicate=bool):
    deadline = monotonic() + 30
    while monotonic() < deadline:
        result = record(path)
        if predicate(result):
            return result
        sleep(0.25)
    raise AssertionError(f"No matching watchdog registration for {path.name}")


if argv[1] == "seed":
    FIXTURE.mkdir()
    wait_for(FIXTURE)
    ORIGINAL.write_text("original\n")
    original_id, _ = wait_for(ORIGINAL)
    ORIGINAL.rename(RENAMED)
    wait_for(RENAMED, lambda row: row is not None and row.id == original_id)
    RENAMED.unlink()
    wait_for(RENAMED, lambda row: row is not None and row.status == "Deleted")
    NESTED.mkdir()
    wait_for(NESTED)
    PERSISTED.write_text("durable fixture\n")
    wait_for(PERSISTED)
elif argv[1] == "verify":
    assert PERSISTED.read_text() == "durable fixture\n"
    assert all(record(path) for path in (FIXTURE, NESTED, PERSISTED))
    post_restart = NESTED / "post-restart.txt"
    post_restart.write_text("watcher survives container recreation\n")
    wait_for(post_restart)
else:
    raise SystemExit("Expected seed or verify")
