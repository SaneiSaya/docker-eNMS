"""Exercise the real ORM listeners on a disposable installer CI database."""

from os import environ
from secrets import token_hex
from warnings import filterwarnings

from flask_login import login_user
from sqlalchemy import select
from sqlalchemy.exc import SAWarning

assert environ.get("ENMS_AUDIT_CI") == "1"
filterwarnings("error", message=r".*Session.add\(\).*flush", category=SAWarning)

from eNMS.database import db
from eNMS.server import server
from eNMS.variables import vs


def verify():
    suffix = token_hex(6)
    name = f"CI audit group {suffix}"
    discarded = f"CI audit rollback {suffix}"
    model = vs.models["changelog"]
    with server.test_request_context("/"):
        admin = db.fetch("user", name="admin", rbac=None)
        login_user(admin)

        def audit_for(label):
            return db.session.execute(
                select(model.type, model.content, model.severity, model.user, model.time)
                .where(model.content.contains(label)).order_by(model.id)
            ).all()

        group = db.factory("group", name=name, description="before", rbac=None)
        db.session.commit()
        assert group.description == "before"
        group.description = "after"
        db.session.commit()
        db.session.delete(group)
        db.session.commit()
        rows = audit_for(name)
        assert [row.content.split(":")[0] for row in rows] == ["CREATION", "UPDATE", "DELETION"], rows
        assert "before" in rows[1].content and "after" in rows[1].content
        assert all(row.type == "changelog" and row.severity == "info" and row.user == "admin"
                   and row.time for row in rows), rows

        db.factory("group", name=discarded, rbac=None)
        db.session.flush()
        assert len(audit_for(discarded)) == 1
        db.session.rollback()
        assert not audit_for(discarded)
        assert db.fetch("group", name=discarded, allow_none=True, rbac=None) is None
    print(f"Mapper audit records, actor attribution and rollback verified on {db.engine.dialect.name}.")


verify()
