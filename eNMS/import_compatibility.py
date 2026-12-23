"""Validate migration archives without executing or extracting their content."""

from base64 import b64decode
from binascii import Error as Base64Error
from dataclasses import dataclass
from hashlib import sha256
from math import isfinite
from pathlib import Path, PurePosixPath
from tarfile import TarError, open as open_tar

from yaml import YAMLError

from eNMS.migration_yaml import load_migration_yaml


class ImportCompatibilityError(ValueError):
    """An import rejected before commit with a safe operator-facing explanation."""

    def __init__(self, message, category="invalid", missing_group=None, group_setup=None):
        super().__init__(message)
        self.category = category
        self.missing_group = missing_group
        self.group_setup = list(group_setup or [])


SERVICE_MODELS = ("service", "workflow_edge")
SHARED = {"[Shared] Start", "[Shared] End", "[Shared] Placeholder"}
LIMIT = 32 * 1024 * 1024
EXPORT_SCHEMA_VERSION = 1


@dataclass
class ImportPlan:
    metadata: dict
    rows: dict
    warnings: list
    transformations: list
    private_values: dict
    ownership_reassignment: dict

    def report(self, target_app):
        return {
            "source_application": self.metadata.get("version") or "unknown",
            "target_application": target_app,
            "source_schema": self.metadata.get("schema_version", "legacy"),
            "target_schema": EXPORT_SCHEMA_VERSION,
            "warnings": self.warnings,
            "transformations": self.transformations,
            "conflicts": [],
            "unsupported": [],
            "missing_dependencies": [],
            "ownership_reassignment": self.ownership_reassignment,
            "group_setup": [
                {"name": group["name"], "permissions": "review_source"}
                for group in self.ownership_reassignment.get("historical_groups", [])
                if group["missing"]
            ],
        }


def failure_report(exc):
    key = {
        "conflict": "conflicts",
        "unsupported": "unsupported",
        "dependency": "missing_dependencies",
    }.get(exc.category, "errors")
    report = {
        "source_application": None, "target_application": None,
        "source_schema": None, "target_schema": EXPORT_SCHEMA_VERSION,
        "warnings": [], "transformations": [], "conflicts": [],
        "unsupported": [], "missing_dependencies": [],
        "group_setup": list(exc.group_setup),
    }
    report[key] = [str(exc)]
    if exc.missing_group and not any(row["name"] == exc.missing_group for row in report["group_setup"]):
        report["group_setup"].append({"name": exc.missing_group, "permissions": "review_source"})
    return {"alert": str(exc), "compatibility_report": report}


def read_yaml(stream, label):
    try:
        return load_migration_yaml(stream)
    except (YAMLError, UnicodeError) as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        raise ImportCompatibilityError(f"Invalid or unsupported YAML in {label}{where}.") from None


def read_archive(stream):
    allowed = {"metadata.yaml", *(f"{name}.yaml" for name in SERVICE_MODELS)}
    payload, archive_root, size = {}, None, 0
    only_directory = None
    try:
        with open_tar(fileobj=stream, mode="r|*") as archive:
            for member in archive:
                path = PurePosixPath(member.name)
                if path.is_absolute() or ".." in path.parts or "\\" in member.name:
                    raise ImportCompatibilityError("Invalid path in the service archive.")
                if member.isdir():
                    if len(path.parts) != 1 or only_directory is not None:
                        raise ImportCompatibilityError("Expected one service export folder.")
                    only_directory = path.parts
                    continue
                if not member.isfile() or len(path.parts) not in (1, 2):
                    raise ImportCompatibilityError("Expected only the regular files of a service export.")
                if path.name not in allowed or path.name in payload:
                    raise ImportCompatibilityError("Unexpected or duplicated file in the service archive.")
                if archive_root is None:
                    archive_root = path.parts[:-1]
                if path.parts[:-1] != archive_root:
                    raise ImportCompatibilityError("Service archive members must share one folder.")
                size += member.size
                if size > LIMIT:
                    raise ImportCompatibilityError("Service export exceeds the 32 MiB uncompressed limit.")
                with archive.extractfile(member) as source:
                    payload[path.name] = read_yaml(source, path.name)
        if only_directory is not None and only_directory != archive_root:
            raise ImportCompatibilityError("Service archive contents do not match its folder.")
    except (TarError, OSError, EOFError) as exc:
        raise ImportCompatibilityError("Could not read the service export. Upload the original .tgz file.") from None
    if not {"metadata.yaml", "service.yaml"} <= set(payload):
        raise ImportCompatibilityError("The archive needs metadata.yaml and service.yaml.")
    return payload["metadata.yaml"], {
        name: payload.get(f"{name}.yaml", []) for name in SERVICE_MODELS
    }


def read_folder(base, name, models, *, allow_legacy_metadata=False, edge_digest=None):
    if not isinstance(name, str) or not name or Path(name).name != name or name in (".", ".."):
        raise ImportCompatibilityError("Select a valid migration folder.")
    folder = Path(base).resolve() / name
    if folder.is_symlink() or not folder.is_dir():
        raise ImportCompatibilityError("The selected migration folder does not exist.")
    payload, size = {}, 0
    paths, missing = {}, []
    for key in ("metadata", *models):
        path = folder / f"{key}.yaml"
        if not path.is_symlink() and not path.exists():
            if key == "metadata" and allow_legacy_metadata:
                payload[key] = {"version": "unknown"}
                continue
            if key != "metadata":
                missing.append(path.name)
                continue
        if path.is_symlink() or not path.is_file():
            raise ImportCompatibilityError(f"Missing or unsafe migration file: {key}.yaml.")
        paths[key] = path
    if missing:
        raise ImportCompatibilityError(
            f"The selected export is missing these files: {', '.join(missing)}. "
            "Unselect the corresponding object types if they are not needed, or choose an export that includes them."
        )
    for key, path in paths.items():
        size += path.stat().st_size
        if size > LIMIT:
            raise ImportCompatibilityError("Selected migration data exceeds the 32 MiB limit.")
        with path.open("rb") as source:
            if key == "workflow_edge" and edge_digest is not None:
                raw = source.read(LIMIT + 1)
                if len(raw) > LIMIT:
                    raise ImportCompatibilityError("Selected migration data exceeds the 32 MiB limit.")
                edge_digest.append(sha256(raw).hexdigest())
                payload[key] = read_yaml(raw, path.name)
            else:
                payload[key] = read_yaml(source, path.name)
    return payload.pop("metadata"), payload


def read_private_value(value, encoding, env, label, prop):
    if not value:
        return None
    if not isinstance(value, (str, bytes)):
        raise ImportCompatibilityError(f"{label}: private field {prop} has an unsupported encoding.")
    try:
        # A legacy deployment without Fernet stored strict Base64. Do not
        # interpret a Fernet token as plaintext if its source key differs.
        if encoding == "base64" or encoding is None and env.fernet_encryption:
            try:
                raw = b64decode(value, validate=True)
                if raw and raw[0] == 0x80:
                    raise ValueError
                return raw.decode("utf-8")
            except (Base64Error, UnicodeError, ValueError):
                if encoding == "base64":
                    raise
        if encoding == "fernet" and not env.fernet_encryption:
            raise ValueError
        return env.get_password(value)
    except Exception:
        raise ImportCompatibilityError(
            f"{label}: private field {prop} cannot be read with this installation's encryption key. "
            "Validate the original key in a staging instance or explicitly re-export without private fields and configure them separately.",
            "unsupported",
        ) from None


def identity_model(model, vs):
    # A joined-inheritance relationship can point to a subtype (for example,
    # WorkflowEdge.workflow), while the export groups it under its root model.
    cls = vs.models[model]
    for root in ("service", "node"):
        if root in vs.models and issubclass(cls, vs.models[root]):
            return root
    return model


def audit_label(value):
    if not isinstance(value, str):
        return ""
    return "".join(char for char in value if char.isprintable())[:120]


def historical_names(value):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and item and item.isprintable() and len(item) <= 255]


def validate_import(metadata, records, vs, db, env, service_archive=False, *, actor=None, environment=False):
    """Normalize known legacy fields and resolve dependencies before writing."""
    if not isinstance(metadata, dict):
        raise ImportCompatibilityError("metadata.yaml must contain an export metadata mapping.")
    metadata = dict(metadata)
    version = metadata.get("version") or "unknown"
    # Upstream's unquoted "version: 4.5" is read as a number by safe YAML.
    if type(version) in (int, float) and isfinite(version) and version > 0:
        version = str(version)
    metadata["version"] = version
    if not isinstance(version, str) or len(version) > 80 or not all(
        char.isalnum() or char in ".-+_ " for char in version
    ):
        raise ImportCompatibilityError("The export version label is invalid.")
    warnings, transformations = [], []
    schema = metadata.get("schema_version", "legacy")
    if schema != "legacy" and (type(schema) is not int or schema < 1):
        raise ImportCompatibilityError("The export schema version is invalid.")
    if schema != EXPORT_SCHEMA_VERSION:
        warnings.append(f"Export schema {schema}; the current schema is {EXPORT_SCHEMA_VERSION}. Records will be checked individually.")
    if version != vs.server_version:
        warnings.append(f"Export version {version}; this server is {vs.server_version}.")
    encoding = metadata.get("secret_encoding")
    if encoding not in (None, "base64", "fernet"):
        raise ImportCompatibilityError("The export declares an unsupported private-field encoding.", "unsupported")
    index, private_values, lookups = {}, {}, {}
    actor_name = getattr(actor, "name", "")
    actor_is_admin = getattr(actor, "is_admin", False)
    managed_ownership = not environment and bool(actor_name and (records.get("service") or records.get("task")))
    if managed_ownership and (records.get("user") or records.get("group")):
        raise ImportCompatibilityError(
            "Automation imports do not restore user or group accounts. Unselect those models. "
            "If a group is needed, review its original name and permissions separately.",
            "unsupported",
        )
    ownership = {
        "owner": actor_name, "services": 0, "tasks": 0,
        "original_creators": [], "historical_groups": [], "historical_grants": [],
    } if managed_ownership else {}
    historical_groups = set()
    historical_owners = set()

    def lookup(model, key, name, rbac):
        cache_key = (model, key, name, rbac)
        if cache_key not in lookups:
            # Avoid eager loading entire existing workflows during preflight.
            columns = ["id", "type"] if model == "service" else ["id"]
            query = db.query(model, rbac=rbac, properties=columns)
            lookups[cache_key] = (
                query.filter(getattr(vs.models[model], key) == name).first()
                if query is not None else None
            )
        return lookups[cache_key]

    for model, entries in records.items():
        if not isinstance(entries, list):
            raise ImportCompatibilityError(f"{model}.yaml must contain a list of records.")
        base = vs.models[model]
        seen = set()
        for ordinal, row in enumerate(entries, 1):
            if not isinstance(row, dict):
                raise ImportCompatibilityError(f"{model} row {ordinal} must be a mapping.")
            name, subtype = row.get("name"), row.get("type", model)
            label = f"{model} row {ordinal}"
            if not isinstance(name, str) or not name.strip():
                raise ImportCompatibilityError(f"{label} is missing its name.")
            if not isinstance(subtype, str) or subtype not in vs.models or not issubclass(vs.models[subtype], base):
                raise ImportCompatibilityError(f"{label} uses an unavailable model. Install its service plugin or re-export from a supported source.", "unsupported")
            key = row.get("path") if model == "file" else name
            if not isinstance(key, str) or not key:
                raise ImportCompatibilityError(f"{label} is missing its file path.")
            if key in seen:
                raise ImportCompatibilityError(f"{label} duplicates another object in the export.")
            seen.add(key)
            row["type"] = subtype
            if managed_ownership and model in ("service", "task") and not (model == "service" and name in SHARED):
                creator = audit_label(row.get("creator"))
                if creator:
                    ownership["original_creators"].append({"object": audit_label(name), "creator": creator})
                historical_owners.update(historical_names(row.pop("owners", None)))
                for permission_key in vs.rbac["rbac_models"].get(model, {}):
                    groups = historical_names(row.pop(permission_key, None))
                    historical_groups.update(groups)
                    ownership["historical_grants"].extend(
                        {"group": group, "object": audit_label(name), "permission": permission_key.removeprefix("rbac_")}
                        for group in groups
                    )
                row.pop("restrict_to_owners", None)
                row.pop("last_modified_by", None)
                if model == "task":
                    row.pop("last_scheduled_by", None)
                if hasattr(vs.models[subtype], "creator"):
                    row["creator"] = actor_name
                ownership["services" if model == "service" else "tasks"] += 1
            if "id" in row:
                row.pop("id")
                if "Database record IDs will be regenerated." not in transformations:
                    transformations.append("Database record IDs will be regenerated.")
            relations = vs.relationships[subtype]
            for prop in relations:
                legacy_id = f"{prop}_id"
                if legacy_id in row:
                    value = row.pop(legacy_id)
                    if value and not row.get(prop):
                        raise ImportCompatibilityError(f"{label} refers to {prop} by ID only. Re-export with named dependencies.")
            if model == "service" and row.get("skip_value") in (True, False, "True", "False"):
                row["skip_value"] = "success" if row["skip_value"] in (True, "True") else "failure"
                if "Legacy Boolean skip values were normalized." not in transformations:
                    transformations.append("Legacy Boolean skip values were normalized.")
            if model == "task":
                row["is_active"] = False
                if "Imported tasks will be inactive." not in transformations:
                    transformations.append("Imported tasks will be inactive.")
            attributes = set(vs.model_properties[subtype]) | set(relations) | {"type"}
            cls = vs.models[subtype]
            for prop, value in row.items():
                if not isinstance(prop, str) or prop not in attributes or (prop not in relations and not hasattr(cls, prop)):
                    shown = prop[:80] if isinstance(prop, str) and prop.isidentifier() else "unrecognized property"
                    raise ImportCompatibilityError(f"{label} contains unsupported field {shown!r}. Re-export with the matching model or plugin.", "unsupported")
                if prop == "source_code" and value is not None and not isinstance(value, str):
                    raise ImportCompatibilityError(f"{label}: source_code must be text.")
                if prop == "initial_payload" and value is not None and not isinstance(value, dict):
                    raise ImportCompatibilityError(f"{label}: initial_payload must be a mapping.")
            # Names on polymorphic base tables must not collide with other subtypes.
            lookup_model = identity_model(model, vs)
            existing = lookup(lookup_model, "path" if model == "file" else "name", key, None)
            reuse = (
                model == "service" and name in SHARED and subtype == "swiss_army_knife_service"
                and (existing is None or existing[1] == subtype)
            )
            if existing and not reuse:
                raise ImportCompatibilityError(f"{label} would overwrite an existing object. Rename one copy at the source or import into an empty staging instance.", "conflict")
            if reuse and row.get("scoped_name", name.removeprefix("[Shared] ")) != name.removeprefix("[Shared] "):
                raise ImportCompatibilityError(f"{label} has a modified built-in workflow marker.", "conflict")
            if reuse and existing and "Built-in workflow markers will be reused unchanged." not in warnings:
                warnings.append("Built-in workflow markers will be reused unchanged.")
            if not (reuse and existing):
                private_values[(subtype, name)] = {
                    field: read_private_value(row.pop(field), encoding, env, label, field)
                    for field in list(row) if field in vs.private_properties_set
                }
            identity = (lookup_model, key)
            if identity in index:
                raise ImportCompatibilityError(f"{label} shares a name with another object in the export.")
            index[identity] = row

    if managed_ownership:
        transformations.append(
            f"Assign ownership of new automation objects to {audit_label(actor_name)}; "
            "do not apply historical grants."
        )
        if historical_owners:
            warnings.append("Historical owners were not applied; no user accounts were created.")
        for group in sorted(historical_groups):
            missing = actor_is_admin and not lookup("group", "name", group, None)
            ownership["historical_groups"].append({"name": group, "missing": missing})
            status = "is missing and was skipped" if missing else "was not applied"
            warnings.append(f"Historical permissions group {group!r} {status}.")
    missing_historical_groups = [
        {"name": group["name"], "permissions": "review_source"}
        for group in ownership.get("historical_groups", []) if group["missing"]
    ]
    services = {row["name"]: row for row in records.get("service", [])}
    root = metadata.get("service")
    if service_archive and (not isinstance(root, str) or root not in services):
        raise ImportCompatibilityError("metadata.yaml does not identify a service in this archive.")
    for model, entries in records.items():
        for ordinal, row in enumerate(entries, 1):
            if environment and model == "service" and row["name"] in SHARED:
                continue
            label = f"{model} row {ordinal}"
            for prop, relation in vs.relationships[row["type"]].items():
                if prop not in row:
                    continue
                target = relation["model"]
                raw = row[prop]
                if relation["list"]:
                    if not isinstance(raw, list):
                        raise ImportCompatibilityError(f"{label}: {prop} must be a list of object names.")
                    names = raw
                else:
                    names = [raw] if raw not in (None, "", []) else []
                for name in names:
                    if not isinstance(name, str) or not name:
                        raise ImportCompatibilityError(f"{label}: {prop} must reference an object by name.")
                    root_model = identity_model(target, vs)
                    bundled = index.get((root_model, name))
                    if environment and root_model == "service" and name in SHARED and prop not in ("services", "source", "destination"):
                        raise ImportCompatibilityError(
                            f"{label}: {prop} cannot change a protected destination workflow marker.",
                            "conflict",
                        )
                    if bundled and issubclass(vs.models[bundled["type"]], vs.models[target]):
                        if environment:
                            inverse = getattr(vs.models[row["type"]], prop).property.back_populates
                            if inverse and inverse in bundled:
                                back = bundled[inverse]
                                if row["name"] not in (back if isinstance(back, list) else [back]):
                                    raise ImportCompatibilityError(
                                        f"{label}: {prop} and its inverse relationship disagree. Correct the export."
                                    )
                        continue
                    if environment and not (
                        root_model == "service" and name in SHARED and prop in ("services", "source", "destination")
                        or target == "user" and name == "admin" and prop == "owners"
                    ):
                        raise ImportCompatibilityError(
                            f"{label}: {prop} requires {target} {audit_label(name)!r} in the migration. "
                            "Include the original dependency; full migration will not bind it to an unrelated destination object.",
                            "dependency",
                        )
                    if root_model == "service" and name not in SHARED:
                        raise ImportCompatibilityError(f"{label}: {prop} requires a service missing from this export. Export the whole workflow or its containing workflow.", "dependency", group_setup=missing_historical_groups)
                    if target == "workflow_edge":
                        raise ImportCompatibilityError(f"{label}: {prop} references an edge missing from this export.", "dependency", group_setup=missing_historical_groups)
                    if not lookup(target, "name", name, "read"):
                        dependency = audit_label(name)
                        raise ImportCompatibilityError(
                            f"{label}: {prop} requires missing or inaccessible {target} {dependency!r}. "
                            "Restore that dependency first; for a group, verify its original name and permissions.",
                            "dependency",
                            missing_group=name if (
                                target == "group" and actor_is_admin and name.isprintable() and len(name) <= 255
                                and not lookup("group", "name", name, None)
                            ) else None,
                            group_setup=missing_historical_groups,
                        )
            if model != "workflow_edge":
                continue
            parent = services.get(row.get("workflow"))
            if not parent or parent["type"] != "workflow":
                raise ImportCompatibilityError(f"{label} does not reference a workflow in the export.")
            members = parent.get("services", [])
            if not row.get("source") or not row.get("destination") or any(
                row[end] not in members for end in ("source", "destination")
            ):
                raise ImportCompatibilityError(f"{label} uses an endpoint not listed in its workflow's services.")
    visited, active = set(), set()

    def visit(name):
        if name in active:
            raise ImportCompatibilityError("Nested workflow references contain a cycle. Correct the workflow before export.")
        if name in visited or name not in services or services[name]["type"] != "workflow":
            return
        active.add(name)
        for child in services[name].get("services", []):
            visit(child)
        active.remove(name)
        visited.add(name)

    for name in services:
        visit(name)
    return ImportPlan(metadata, records, warnings, transformations, private_values, ownership)
