"""Operator-only import of the original, image-bundled training inventory."""

from fcntl import LOCK_EX, flock
from os import O_CREAT, O_NOFOLLOW, O_WRONLY, fdopen, open as open_fd
from pathlib import Path, PurePosixPath
from secrets import token_urlsafe

import click

from eNMS.controller import controller
from eNMS.database import db
from eNMS.environment import env
from eNMS.migration_yaml import load_migration_yaml
from eNMS.variables import vs


DEMO_DIR = Path("/opt/enms-demo")
DEMO_MODELS = (
    "user", "group", "device", "file", "link", "service", "network",
    "workflow_edge", "task", "credential", "pool",
)
BASELINE_SERVICES = {"[Shared] Start", "[Shared] End", "[Shared] Placeholder", "cluster_monitoring"}
VERSION = "upstream-demo-v1"


def load_demo():
    models = {}
    for model in DEMO_MODELS:
        with (DEMO_DIR / f"{model}.yaml").open() as source:
            rows = load_migration_yaml(source) or []
        filtered = []
        for row in rows:
            subtype = row.get("type", model)
            row.pop("id", None)
            for relation_name in vs.relationships[subtype]:
                row.pop(f"{relation_name}_id", None)
            if model == "user" and row["name"] == "admin":
                continue
            for key, relation in vs.relationships[subtype].items():
                if relation["model"] != "user" or key not in row:
                    continue
                if relation["list"]:
                    row[key] = [name for name in row[key] or [] if name != "admin"]
                elif row[key] == "admin":
                    row.pop(key)
            for key in vs.private_properties_set:
                row.pop(key, None)
            if model == "user":
                # New training accounts are local-only; the operator may reset
                # their unknown random passwords if needed. Never reuse hashes.
                row.update(password=token_urlsafe(48), is_admin=False, authentication="database")
            if model == "service":
                row["disabled"] = True
            if model == "task":
                row["is_active"] = False
            if model == "file":
                # The image already provides the original example files. Do not
                # create an entry that points outside the app's files volume.
                path = PurePosixPath(row["path"])
                if not path.is_absolute() or ".." in path.parts:
                    raise ValueError("Invalid bundled file path")
            filtered.append(row)
        models[model] = filtered
    return models


def check_collisions(models):
    for model, rows in models.items():
        if model == "file":
            # Keyed by path. Existing objects are resolved read-only by the importer.
            continue
        names = {row["name"] for row in rows}
        if model == "service":
            names.difference_update(BASELINE_SERVICES)
        query_model = "node" if model in {"device", "network"} else model
        table = vs.models[query_model]
        if names and db.query(query_model, rbac=None).filter(table.name.in_(names)).first():
            raise click.ClickException(
                f"Existing {model} names overlap the demo data. No records were changed; "
                "use a separate training installation."
            )


@click.command("demo-import")
@click.option("--existing", is_flag=True, help="Import into a backed-up training installation.")
def demo_import(existing):
    """Import bundled training objects without restoring upstream secrets or active jobs."""
    if env.use_vault:
        raise click.ClickException("Use a separate managed training installation without Vault.")
    if not DEMO_DIR.is_dir() or not vs.setup_path.is_dir():
        raise click.ClickException("The managed Docker demo fixtures and setup volume are required.")
    marker = vs.setup_path / ".demo-imported"
    lock = vs.setup_path / ".demo-import.lock"
    # Serialize operator invocations in the Compose project, including installer reruns.
    with fdopen(open_fd(lock, O_CREAT | O_WRONLY | O_NOFOLLOW, 0o600), "w") as handle:
        flock(handle, LOCK_EX)
        if not db.fetch("user", name="admin", rbac=None, allow_none=True):
            raise click.ClickException("Start and initialize the application before importing the demo.")
        if marker.is_file():
            if marker.read_text().strip() == VERSION and db.fetch(
                "task", name="Configuration Poller", rbac=None, allow_none=True
            ):
                click.echo("Bundled demo data is already imported.")
                return
            raise click.ClickException("Existing demo marker does not match this database; review your backups.")
        if not existing and db.query("device", rbac=None).first() is not None:
            raise click.ClickException("Existing inventory found. Back up the training installation and use --existing.")
        previous_logging = env.log_events
        try:
            models = load_demo()
            check_collisions(models)
            # Preserve supplied pool memberships; do not recompute demo filters
            # against existing infrastructure during an import.
            controller._migration_import(
                models, "migrations", name="examples", import_export_types=DEMO_MODELS,
                skip_pool_update=True,
            )
            db.session.commit()
        except click.ClickException:
            db.session.rollback()
            raise
        except Exception as exc:
            db.session.rollback()
            # Do not print fixture contents or database connection settings.
            detail = str(exc) if isinstance(exc, ValueError) and str(exc).startswith("Could not import bundled ") else type(exc).__name__
            raise click.ClickException(f"Demo import aborted and changes rolled back ({detail}).") from None
        finally:
            env.log_events = previous_logging
        with fdopen(open_fd(marker, O_CREAT | O_WRONLY | O_NOFOLLOW, 0o600), "w") as record:
            record.write(f"{VERSION}\n")
        click.echo("Bundled demo data imported. Demo tasks are inactive.")
