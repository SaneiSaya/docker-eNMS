"""Force an isolated DB write failure after the first phase of a valid import."""

from flask_login import login_user
from sqlalchemy import event

from eNMS.controller import controller
from eNMS.database import db
from eNMS.server import server
from eNMS.variables import vs


def fail_edge(*_):
    raise RuntimeError("disposable CI flush failure")


prefix = "Compatibility CI rollback"
records = {
    "service": [
        {"name": prefix, "type": "workflow", "scoped_name": prefix,
         "services": ["[Shared] Start", "[Shared] End"]},
    ],
    "workflow_edge": [
        {"name": prefix + " edge", "type": "workflow_edge", "subtype": "success",
         "workflow": prefix, "source": "[Shared] Start", "destination": "[Shared] End"}
    ],
}
with server.test_request_context("/"):
    login_user(db.fetch("user", name="admin", rbac=None))
    edge_model = vs.models["workflow_edge"]
    event.listen(edge_model, "before_insert", fail_edge)
    try:
        result = controller._compatible_import(
            {"version": "4.5", "service": prefix}, records, True, service_archive=True
        )
    finally:
        event.remove(edge_model, "before_insert", fail_edge)
    assert "no records were committed" in result["alert"], result
    assert not db.fetch("service", name=prefix, allow_none=True, rbac=None)
    assert not db.fetch("workflow_edge", name=prefix + " edge", allow_none=True, rbac=None)
print("A failed second phase rolled back the first service phase and all workflow edges.")
