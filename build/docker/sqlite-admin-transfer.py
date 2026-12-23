"""Host-admin-only bridge: copy an encrypted local admin credential to fresh acceptance SQLite.

Run export in the existing app and seed in a new isolated acceptance container
on the same host. Never print the pipe to a terminal or redirect it to a file.
"""
import os
from pathlib import Path
from secrets import token_urlsafe
import sqlite3
import sys

from cryptography.fernet import Fernet, InvalidToken

DB_PATH = Path("/var/lib/enms/sqlite/application.db")
SQLITE_URL = f"sqlite:///{DB_PATH}"
MAX_TOKEN = 4096


def validate_token(token):
    if not token or len(token) > MAX_TOKEN:
        raise ValueError("missing or invalid local credential")
    try:
        stored_hash = Fernet(os.environ["FERNET_KEY"]).decrypt(token)
    except (InvalidToken, KeyError, ValueError):
        raise ValueError("cannot read credential with the current application key") from None
    if not stored_hash.startswith((b"$argon2i$", b"$argon2id$", b"$argon2d$")):
        raise ValueError("the destination operator must use a supported local admin account")


def export():
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    url = make_url(os.environ["DATABASE_URL"])
    if url.get_backend_name() not in ("mysql", "mariadb") or os.environ.get("ENMS_VAULT_ENABLED") == "1":
        raise ValueError("source must be the existing local MariaDB-backed container without Vault")
    if sys.stdout.isatty():
        raise ValueError("pipe the encrypted credential directly into the seed command")
    engine = create_engine(url, hide_parameters=True)
    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT password, is_admin, authentication FROM `user` WHERE name=:name"),
            {"name": "admin"},
        ).one()
    engine.dispose()
    if not row.is_admin or row.authentication != "database" or not row.password:
        raise ValueError("source administrator is not a local password administrator")
    token = row.password.encode("ascii")
    validate_token(token)
    sys.stdout.buffer.write(token + b"\n")


def seed():
    if (
        os.environ.get("ENMS_DOCKER_MANAGED") != "1"
        or os.environ.get("ENMS_SQLITE_ACCEPTANCE") != "1"
        or os.environ.get("SCHEDULER_ACTIVE") != "0"
        or os.environ.get("ENMS_VAULT_ENABLED") == "1"
        or os.environ.get("DATABASE_URL") != SQLITE_URL
    ):
        raise ValueError("seed is restricted to the isolated SQLite acceptance overlay without Vault")
    mountpoints = {line.split()[4] for line in Path("/proc/self/mountinfo").read_text().splitlines()}
    if str(DB_PATH.parent) not in mountpoints:
        raise ValueError("the persistent SQLite volume is not mounted")
    token = sys.stdin.buffer.read(MAX_TOKEN + 2).strip()
    validate_token(token)
    fd = os.open(DB_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    os.close(fd)

    # Initialize the stock database using a one-shot random password. This
    # container has no service ports and never accepts an incoming request.
    os.environ["ENMS_ADMIN_PASSWORD"] = token_urlsafe(48)
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import eNMS  # noqa: F401; initializes the database and default configuration

    with sqlite3.connect(DB_PATH) as connection:
        cursor = connection.execute(
            """UPDATE "user" SET password=? WHERE name='admin'
               AND is_admin=1 AND authentication='database'""",
            (token.decode("ascii"),),
        )
        if cursor.rowcount != 1:
            raise ValueError("expected exactly one freshly initialized local administrator")
    print("Fresh SQLite acceptance database prepared with the existing local admin password.")


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["export"]:
            export()
        elif sys.argv[1:] == ["seed"]:
            seed()
        else:
            raise ValueError("expected export or seed")
    except Exception as error:
        # Never print SQL parameters, password material, DSNs, or tracebacks.
        print(f"SQLite admin transfer refused ({type(error).__name__}); no MariaDB data was changed.", file=sys.stderr)
        sys.exit(1)
