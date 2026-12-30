"""Release thread-local database sessions at their ownership boundaries."""

from contextlib import contextmanager


def register_session_cleanup(app, db):
    @app.teardown_appcontext
    def remove_session(error):
        # Includes template queries and error handlers outside session_scope.
        db.session.remove()


@contextmanager
def worker_session(db):
    # Synchronous REST runs can borrow the caller's transaction.
    owns_session = not db.session.registry.has()
    try:
        yield
    finally:
        if owns_session:
            db.session.remove()
