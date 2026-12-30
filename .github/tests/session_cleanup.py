"""Run with python .github/tests/session_cleanup.py without booting eNMS."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from flask import Flask, render_template_string
from sqlalchemy import create_engine, text
from sqlalchemy.orm import scoped_session, sessionmaker
from sqlalchemy.pool import QueuePool


def test_session_cleanup():
    cleanup = run_path(str(Path(__file__).resolve().parents[2] / "eNMS/session_cleanup.py"))
    with TemporaryDirectory() as tmp:
        engine = create_engine(
            f"sqlite:///{tmp}/application.db", poolclass=QueuePool,
            pool_size=1, max_overflow=0, pool_timeout=0.2,
            connect_args={"check_same_thread": False},
        )
        db = SimpleNamespace(session=scoped_session(sessionmaker(bind=engine)))
        app = Flask(__name__)
        app.testing = True
        cleanup["register_session_cleanup"](app, db)

        @app.context_processor
        def parameters():
            return {"value": db.session.scalar(text("SELECT 1"))}

        @app.get("/login")
        def login():
            return render_template_string("{{ value }}")

        @cleanup["worker_session"](db)
        def job(fail=False):
            db.session.execute(text("SELECT 1"))
            if fail:
                raise RuntimeError("expected")

        @app.get("/fail")
        def fail():
            db.session.execute(text("SELECT 1"))
            raise RuntimeError("expected")

        def check():
            client = app.test_client()
            assert client.get("/login").data == b"1"
            assert engine.pool.checkedout() == 0
            job()
            assert not db.session.registry.has()
            for call in (lambda: client.get("/fail"), lambda: job(True)):
                try:
                    call()
                except RuntimeError as exc:
                    assert str(exc) == "expected"
                else:
                    raise AssertionError("exception swallowed")
                assert not db.session.registry.has()
                assert engine.pool.checkedout() == 0
            with app.app_context():
                caller = db.session()
                transaction = caller.begin()
                job()
                assert db.session() is caller and transaction.is_active
            assert engine.pool.checkedout() == 0

        with ThreadPoolExecutor(max_workers=1) as worker:
            for _ in range(25):
                check()
                worker.submit(check).result()
        engine.dispose()


if __name__ == "__main__":
    test_session_cleanup()
