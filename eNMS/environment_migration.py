"""Plan an explicit, additive environment migration before any writes."""
from hashlib import sha256
from collections import defaultdict
from json import JSONDecodeError, dumps, loads
from re import fullmatch

from itsdangerous import BadData, URLSafeTimedSerializer
from yaml import safe_dump
from sqlalchemy import text

from eNMS.import_compatibility import ImportCompatibilityError, SHARED, identity_model
from eNMS.workflow_migration_review import review_workflow_edges

ADMIN = "admin"
MIGRATED_AUTH_PREFIX = "migration:"
POLICIES = {"definitions_only", "restore"}


def migration_auth_pending(user):
    """Imported identities are unusable until their provider is provisioned."""
    method = getattr(user, "authentication", None)
    return isinstance(method, str) and method.startswith(MIGRATED_AUTH_PREFIX)


def resolve_choices(value):
    try:
        if isinstance(value, str):
            value = loads(value)
    except JSONDecodeError:
        raise ImportCompatibilityError("Conflict choices must be a JSON object.") from None
    if value is None:
        return {}
    if not isinstance(value, dict) or any(not isinstance(v, dict) for v in value.values()):
        raise ImportCompatibilityError("Choose a new name for each conflicting object.")
    return value


def safe_name(name):
    return name if (
        isinstance(name, str) and 0 < len(name) <= 255 and name == name.strip()
        and name.isprintable() and not set("/\\'\"") & set(name)
    ) else None


def name_conflict(kind, model, name, sources, *, rename=False, destination=None):
    return {
        "type": kind, "model": model, "name": name,
        "source_rows": sources, "actions": ["rename"] if rename else [],
        "destination_name": destination,
    }


def source_names(rows, vs):
    """Native service identity is the exact unique name, not scoped_name."""
    service_parents = defaultdict(set)
    services = rows.get("service", [])
    if not isinstance(services, list):
        raise ImportCompatibilityError("service.yaml must contain a list of records.")
    for row in services:
        if not isinstance(row, dict) or row.get("type") != "workflow":
            continue
        parent = row.get("name")
        members = row.get("services")
        if safe_name(parent) and isinstance(members, list):
            for name in members:
                if safe_name(name):
                    service_parents[name].add(parent)
    index = defaultdict(list)
    for model, entries in rows.items():
        if not isinstance(entries, list):
            raise ImportCompatibilityError(f"{model}.yaml must contain a list of records.")
        root = identity_model(model, vs)
        for ordinal, row in enumerate(entries, 1):
            name = row.get("name") if isinstance(row, dict) else None
            if not safe_name(name):
                raise ImportCompatibilityError(f"{model} row {ordinal} has an invalid name.")
            parents = set(service_parents[name]) if model == "service" else set()
            if model == "service" and isinstance(row.get("workflows"), list):
                parents.update(parent for parent in row["workflows"] if safe_name(parent))
            source_id = row.get("id")
            scoped_name = row.get("scoped_name")
            index[root, name].append({
                "model": model, "name": name, "row": ordinal,
                "id": source_id if type(source_id) is int else source_id if safe_name(source_id) else None,
                "parents": sorted(parents), "scoped_name": scoped_name if safe_name(scoped_name) else None,
            })
    return index


def destination_name_groups(db, names):
    """Ask MariaDB/MySQL to compare names using the actual destination column."""
    if db.engine.dialect.name not in ("mysql", "mariadb"):
        return []
    tables = defaultdict(list)
    for root, name in names:
        tables[root].append(name)
    conflicts = []
    for table, incoming in tables.items():
        if len(incoming) < 2:
            continue
        charset, collation = db.session.execute(text("""
            SELECT CHARACTER_SET_NAME, COLLATION_NAME FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table AND COLUMN_NAME = 'name'
        """), {"table": table}).one()
        if not all(isinstance(value, str) and fullmatch(r"[A-Za-z0-9_]+", value) for value in (charset, collation)):
            raise ImportCompatibilityError("Could not verify destination object-name comparison rules.")
        # Compare server-side, including accent, width and pad rules. Python
        # casefold differs on both SQLite and case-insensitive MySQL collations.
        matches = db.session.execute(text(f"""
            SELECT ordinal, first_ordinal FROM (
                SELECT ordinal, COUNT(*) OVER (PARTITION BY cmp) AS copies,
                       MIN(ordinal) OVER (PARTITION BY cmp) AS first_ordinal
                FROM (
                    SELECT ordinal, CONVERT(item USING {charset}) COLLATE {collation} AS cmp
                    FROM JSON_TABLE(:names, '$[*]' COLUMNS (
                        ordinal FOR ORDINALITY, item VARCHAR(255) PATH '$'
                    )) AS source_names
                ) AS normalized
            ) AS compared WHERE copies > 1 ORDER BY ordinal
        """), {"names": dumps(incoming, ensure_ascii=True)})
        groups = defaultdict(list)
        for ordinal, first in matches:
            groups[first].append((table, incoming[ordinal - 1]))
        conflicts.extend(groups.values())
    return conflicts


# Explicit no-grant mappings for stale entries shipped in the v4.6
# migration examples. Neither entry has a handler in the tagged 4.6
# distribution. If a destination registers one, retain the exact grant.
LEGACY_INERT_PERMISSIONS = {
    ("get_requests", "/settings_panel_form"),
    ("post_requests", "/rest/create_pool"),
}


def review_group_permissions(groups, vs, source_version):
    """Keep live runtime grants exact, and report every nonportable entry."""
    allowed = {
        "menu": vs.rbac["menu"],
        "pages": vs.rbac["all_pages"],
        **{field: vs.rbac[field] for field in vs.rbac["form_properties"] if field not in ("menu", "pages")},
        **{f"{model}_access": grants for model, grants in vs.rbac["rbac_models"].items()},
    }
    policies, issues = {}, []
    for ordinal, row in enumerate(groups, 1):
        permissions = policies[row["name"]] = {}
        for field, choices in allowed.items():
            if field not in row:
                continue
            values = row[field]
            if not isinstance(values, list):
                issues.append({
                    "group": row["name"], "row": ordinal, "field": field,
                    "position": None, "permission": None, "status": "invalid_list",
                })
                continue
            retained = permissions[field] = []
            for position, value in enumerate(values, 1):
                if isinstance(value, str) and value in choices:
                    retained.append(value)
                    continue
                text = isinstance(value, str)
                # Restrict the verified no-grant mapping to the 4.6 source
                # baseline; never guess a rename or match by suffix.
                inactive = text and source_version in ("4.6", "4.6.0", "v4.6") and (
                    field, value
                ) in LEGACY_INERT_PERMISSIONS
                issues.append({
                    "group": row["name"], "row": ordinal, "field": field,
                    "position": position,
                    "permission": value if text and len(value) <= 512 and value.isprintable() else None,
                    "status": "legacy_no_grant" if inactive else "unavailable" if text else "invalid_entry",
                })
    return policies, issues


# These are inverse scheduling links, not inputs needed to define or run
# a service or to determine which devices a pool contains. Fail closed on
# any other relationship targeting Task, including future extensions.
OPTIONAL_TASK_ASSOCIATIONS = {
    "device": "devices",
    "pool": "pools",
    "service": "service",
}


def omit_unselected_task_associations(rows, vs):
    if "task" in rows:
        return []
    omitted = []
    for model, entries in rows.items():
        for ordinal, row in enumerate(entries, 1):
            if "tasks" not in row:
                continue
            subtype = row.get("type", model)
            if not isinstance(subtype, str) or subtype not in vs.models:
                continue  # The existing compatibility checks reject unknown models.
            if not issubclass(vs.models[subtype], vs.models[model]):
                continue
            cls = vs.models[subtype]
            inverse = next((
                expected for base, expected in OPTIONAL_TASK_ASSOCIATIONS.items()
                if issubclass(cls, vs.models[base])
            ), None)
            if not inverse:
                continue
            relation = vs.relationships[subtype].get("tasks")
            if not relation or relation["model"] != "task" or not relation["list"]:
                continue
            if getattr(vs.models[subtype], "tasks").property.back_populates != inverse:
                continue
            names = row["tasks"]
            if not isinstance(names, list) or any(
                not isinstance(name, str) or not name.strip() or len(name) > 255
                or not name.isprintable() for name in names
            ):
                raise ImportCompatibilityError(
                    f"{model} row {ordinal}: tasks must be a list of task names."
                )
            for name in dict.fromkeys(names):
                omitted.append({
                    "model": model, "row": ordinal, "name": row["name"],
                    "field": "tasks", "task": name, "reason": "tasks_not_selected",
                })
            del row["tasks"]
    return omitted


def prepare_environment(rows, choices, policy, vs, db, env, source_version=None):
    if not isinstance(policy, str) or policy not in POLICIES:
        raise ImportCompatibilityError("Choose a supported private-field policy.")
    if policy == "restore" and env.use_vault:
        raise ImportCompatibilityError(
            "Restore secrets separately in Vault. External writes cannot roll back with the database.",
            "unsupported",
        )
    admin = db.fetch("user", name=ADMIN, allow_none=True, rbac=None)
    if admin is None or not admin.is_admin:
        raise ImportCompatibilityError("Initialize and verify the destination administrator before migrating.")
    report = {
        "import_mode": "environment",
        "credential_policy": policy,
        "object_counts": {},
        "conflict_details": [],
        "privileged_users": [],
        "group_policies": [],
        "renamed_objects": [],
        "object_grants": [],
        "warnings": [],
        "transformations": [],
    }
    if rows.get("file"):
        raise ImportCompatibilityError(
            "File metadata and file contents are not part of this database transaction. "
            "Copy and validate application files separately, then unselect Files.",
            "unsupported",
        )
    report["object_counts"] = {
        model: {"source": len(entries), "create": 0, "reuse": 0}
        for model, entries in rows.items() if isinstance(entries, list)
    }
    originals = source_names(rows, vs)
    for (_root, name), sources in originals.items():
        if len(sources) > 1:
            report["conflict_details"].append(name_conflict(
                "source_duplicate", sources[0]["model"], name, sources,
            ))
    if report["conflict_details"]:
        return report
    report["omitted_task_associations"] = omit_unselected_task_associations(rows, vs)
    if report["omitted_task_associations"]:
        report["transformations"].append(
            "Tasks were not selected. Listed schedule associations will not be restored; "
            "the migration never uses existing destination tasks as substitutes."
        )
    edge_review = report["workflow_edge_review"] = review_workflow_edges(rows)
    if edge_review["normalized"]:
        report["transformations"].append(
            "Workflow edge references with unambiguous exported IDs were converted to exact source names."
        )
    group_permissions, permission_details = review_group_permissions(rows.get("group", []), vs, source_version)
    report["permission_details"] = permission_details
    if any(item["status"] == "legacy_no_grant" for item in permission_details):
        report["transformations"].append(
            "Listed obsolete permission entries have no grant in the standard eNMS 4.6 build. "
            "They are excluded on apply rather than replaced with broader access."
        )
    original_groups = destination_name_groups(db, originals)
    original_collisions = {key for group in original_groups for key in group}
    renames, found, eligible, preflight_names = {}, set(), set(), {}
    group_memberships, user_memberships = {}, {}
    source_admin = False
    for model, entries in rows.items():
        for ordinal, row in enumerate(entries, 1):
            name = row["name"]
            root = identity_model(model, vs)
            key = (root, name)
            existing = db.query(root, rbac=None, properties=["id", "name", *(["type"] if root == "service" else [])]).filter(
                vs.models[root].name == name
            ).first()
            if root == "user" and existing and existing.id == admin.id:
                if name != ADMIN:
                    raise ImportCompatibilityError("A source username aliases the protected administrator name.", "conflict")
                source_admin = True
                report["object_counts"][model]["reuse"] += 1
                continue
            if root == "service" and name in SHARED:
                if row.get("type") != "swiss_army_knife_service":
                    raise ImportCompatibilityError("An imported workflow marker uses the wrong model.", "conflict")
                if existing and existing.type == "swiss_army_knife_service" and existing.name == name:
                    report["object_counts"][model]["reuse"] += 1
                    continue
                raise ImportCompatibilityError("Initialize the destination's built-in workflow markers before migrating.")
            report["object_counts"][model]["create"] += 1
            new_name = choices.get(model, {}).get(name)
            if existing or key in original_collisions:
                found.add((model, name))
                can_rename = model != "user" or row.get("authentication", "database") in ("database", f"{MIGRATED_AUTH_PREFIX}database")
                if can_rename:
                    eligible.add((model, name))
                if existing and (new_name is None or not can_rename):
                    report["conflict_details"].append(name_conflict(
                        "destination_conflict", model, name, originals[key],
                        rename=can_rename, destination=existing.name,
                    ))
                if new_name is not None and can_rename:
                    if not safe_name(new_name) or (model == "service" and new_name.startswith("[")):
                        raise ImportCompatibilityError(f"{model} row {ordinal} has an invalid replacement name.", "conflict")
                    if model == "service":
                        preflight_names[name] = new_name
                    else:
                        renames[key] = new_name
            if model == "group":
                group_memberships[name] = row.get("users")
            elif model == "user":
                user_memberships[name] = row.get("groups")
    if {(model, name) for model, values in choices.items() for name in values} - found:
        raise ImportCompatibilityError("A conflict choice no longer matches the destination. Review it again.", "conflict")

    report["warnings"].append(
        "Do not enable jobs until credentials, external authentication, and execution targets have been reviewed."
    )
    if policy == "definitions_only":
        report["transformations"].append("Private values will not be loaded. Configure destination credentials separately.")
    report["transformations"].append(
        "The destination admin is preserved, including its password and memberships. "
        "Source memberships for admin are not applied; ownership references to admin use the destination account."
    )
    if source_admin:
        rows["user"] = [row for row in rows["user"] if row["name"] != ADMIN]
    for row in rows.get("group", []):
        if isinstance(row.get("users"), list):
            row["users"] = [name for name in row["users"] if name != ADMIN]
    if report["conflict_details"]:
        for group in original_groups:
            if any(choices.get(originals[key][0]["model"], {}).get(key[1]) for key in group):
                continue
            sources = [entry for key in group for entry in originals[key]]
            for entry in sources:
                model, name = entry["model"], entry["name"]
                if not any(item["model"] == model and item["name"] == name for item in report["conflict_details"]):
                    report["conflict_details"].append(name_conflict(
                        "source_collation_conflict", model, name, sources, rename=(model, name) in eligible,
                    ))
        return report

    # Native exports store group membership on the Group side. Also accept
    # older User.groups, but never silently reconcile disagreeing copies.
    for user, groups in user_memberships.items():
        if isinstance(groups, list):
            for group, users in group_memberships.items():
                if isinstance(users, list) and ((user in users) != (group in groups)):
                    raise ImportCompatibilityError("User and group membership records disagree. Correct the source export.")

    complete_service_renames(rows.get("service", []), preflight_names, renames)
    target_names = defaultdict(list)
    for model, entries in rows.items():
        for ordinal, row in enumerate(entries, 1):
            name = row["name"]
            root = identity_model(model, vs)
            subtype = row.get("type", model)
            if not isinstance(subtype, str) or subtype not in vs.models:
                raise ImportCompatibilityError(f"{model} row {ordinal} uses an unsupported model.", "unsupported")
            if not issubclass(vs.models[subtype], vs.models[model]):
                raise ImportCompatibilityError(f"{model} row {ordinal} uses an unsupported model.", "unsupported")
            new_name = renames.get((root, name), name)
            if not safe_name(new_name):
                raise ImportCompatibilityError(f"{model} row {ordinal} has an invalid destination name.", "conflict")
            target_names[root, new_name].extend(originals[root, name])
            if (model == "service" and name in SHARED):
                continue
            if new_name != name:
                existing_target = db.query(root, rbac=None, properties=["id"]).filter(vs.models[root].name == new_name).first()
                if existing_target:
                    if name in choices.get(model, {}):
                        destination_name = db.session.query(vs.models[root].name).filter(vs.models[root].name == new_name).scalar()
                        report["conflict_details"].append(name_conflict(
                            "destination_conflict", model, name, originals[root, name],
                            rename=True, destination=destination_name,
                        ))
                    else:
                        raise ImportCompatibilityError(
                            f"Renaming a parent workflow creates another {model} conflict. Choose a different parent name.",
                            "conflict",
                        )
                report["renamed_objects"].append({"model": model, "from": name, "to": new_name})
                row["name"] = new_name
            if model == "service" and name in preflight_names:
                row["scoped_name"] = preflight_names[name]
            for prop, relation in vs.relationships[subtype].items():
                target = identity_model(relation["model"], vs)
                if prop not in row:
                    continue
                value = row[prop]
                if relation["list"] and isinstance(value, list):
                    row[prop] = [renames.get((target, item), item) if isinstance(item, str) else item for item in value]
                elif isinstance(value, str):
                    row[prop] = renames.get((target, value), value)
            if isinstance(row.get("positions"), dict):
                row["positions"] = {renames.get(("service", k), k): v for k, v in row["positions"].items()}
            for prop in ("creator", "last_modified_by", "last_scheduled_by"):
                if isinstance(row.get(prop), str):
                    row[prop] = renames.get(("user", row[prop]), row[prop])
            if model == "user":
                if "is_admin" in row and type(row["is_admin"]) is not bool:
                    raise ImportCompatibilityError(f"User row {ordinal} has a non-Boolean administrator flag.")
                auth = row.get("authentication", "database")
                if isinstance(auth, str):
                    auth = auth.removeprefix(MIGRATED_AUTH_PREFIX)
                if not isinstance(auth, str) or auth not in vs.settings["authentication"]["methods"]:
                    raise ImportCompatibilityError(f"User row {ordinal} uses authentication unavailable on the destination.", "unsupported")
                if row.get("is_admin"):
                    report["privileged_users"].append({"name": row["name"], "authentication": auth})
                # Preserve the intended provider, but never bind an imported
                # identity to a directory without explicit destination review.
                row["authentication"] = f"{MIGRATED_AUTH_PREFIX}{auth}"
                row.pop("password", None)
            model_grants = {
                field: row[field] for field in vs.rbac["rbac_models"].get(model, {})
                if isinstance(row.get(field), list) and all(isinstance(entry, str) for entry in row[field])
            }
            if model in vs.rbac["rbac_models"]:
                owners = row.get("owners", [])
                if isinstance(owners, list) and all(isinstance(owner, str) for owner in owners):
                    report["object_grants"].append({
                        "model": model, "name": row["name"], "owners": owners, "permissions": model_grants,
                    })
            if model == "group":
                for flag in ("admin_only", "force_read_access"):
                    if flag in row and type(row[flag]) is not bool:
                        raise ImportCompatibilityError(f"Group row {ordinal} has a non-Boolean {flag!r} flag.")
                permissions = group_permissions[name]
                row.update(permissions)
                report["group_policies"].append({
                    "name": row["name"], "permissions": permissions, "members": row.get("users", []),
                    "force_read_access": row.get("force_read_access", False) is True,
                })
            if policy == "definitions_only":
                for prop in row.keys() & vs.private_properties_set:
                    row.pop(prop)
    remaining = [group for group in destination_name_groups(db, target_names)]
    remaining.extend([[key] for key, sources in target_names.items() if len(sources) > 1])
    for group in remaining:
        sources = [entry for key in group for entry in target_names[key]]
        for entry in sources:
            model, name = entry["model"], entry["name"]
            if not any(c["type"] == "source_collation_conflict" and
                       c["model"] == model and c["name"] == name for c in report["conflict_details"]):
                report["conflict_details"].append(name_conflict(
                    "source_collation_conflict", model, name, sources, rename=(model, name) in eligible,
                ))
    if report["renamed_objects"]:
        report["warnings"].append(
            "Only named relationships and workflow positions are rewritten. Review scripts, free-form filters and payloads for old names."
        )
    report["warnings"].append(
        "Imported accounts cannot sign in until the destination administrator explicitly sets their authentication method. Source user passwords are not migrated."
    )
    return report


def complete_service_renames(services, scoped_renames, renames):
    if not scoped_renames:
        return
    source = {row["name"]: row for row in services}
    parents = {}
    for row in services:
        members = row.get("services", [])
        if row.get("type") == "workflow" and isinstance(members, list):
            for member in members:
                if isinstance(member, str):
                    parents.setdefault(member, []).append(row["name"])
    resolved, active = {}, set()

    def rename(name):
        if name in resolved:
            return resolved[name]
        if name in active:
            raise ImportCompatibilityError("Nested workflow references contain a cycle.")
        if name in SHARED:
            return name
        active.add(name)
        row = source[name]
        scoped = row.get("scoped_name")
        if not isinstance(scoped, str) or not scoped:
            raise ImportCompatibilityError("The legacy service lacks a scoped name needed to resolve this conflict.")
        prefix = "[Shared] " if row.get("shared") else ""
        parent_renamed = False
        if not prefix and parents.get(name):
            candidates = parents[name]
            moved = {parent: rename(parent) for parent in candidates if parent in source}
            matches = [parent for parent in candidates if name == f"[{parent}] {scoped}"]
            if len(matches) == 1:
                parent = matches[0]
                prefix = f"[{moved.get(parent, parent)}] "
                parent_renamed = moved.get(parent, parent) != parent
            elif name in scoped_renames or any(old != new for old, new in moved.items()):
                raise ImportCompatibilityError("Ambiguous legacy workflow naming. Resolve this conflict on an isolated destination.")
        result = prefix + scoped_renames.get(name, scoped) if (name in scoped_renames or parent_renamed) else name
        active.remove(name)
        resolved[name] = result
        return result

    for name, row in source.items():
        if name in SHARED:
            continue
        result = rename(name)
        if result != name:
            renames["service", name] = result


def review_state(metadata, rows, choices, policy, report):
    data = safe_dump([metadata, rows, choices, policy, report], sort_keys=False)
    return sha256(data.encode()).hexdigest()


def review_token(key, actor_id, state, token=None):
    serializer = URLSafeTimedSerializer(key, salt="enms-environment-migration-v1")
    expected = {"actor": str(actor_id), "state": state}
    if token is None:
        return serializer.dumps(expected)
    try:
        return token and serializer.loads(token, max_age=900) == expected
    except (BadData, TypeError, ValueError):
        return False
