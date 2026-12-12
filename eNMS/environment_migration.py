"""Plan an explicit, additive environment migration before any writes."""
from hashlib import sha256
from json import JSONDecodeError, loads

from itsdangerous import BadData, URLSafeTimedSerializer
from yaml import safe_dump

from eNMS.import_compatibility import ImportCompatibilityError, SHARED, identity_model

ADMIN = "admin"
MIGRATED_AUTH_PREFIX = "migration:"
POLICIES = {"definitions_only", "restore"}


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


def prepare_environment(rows, choices, policy, vs, db, env):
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
    indexes, renames, found, preflight_names = {}, {}, set(), {}
    group_memberships, user_memberships = {}, {}
    source_admin = False
    for model, entries in rows.items():
        if not isinstance(entries, list):
            raise ImportCompatibilityError(f"{model}.yaml must contain a list of records.")
        report["object_counts"][model] = {"source": len(entries), "create": 0, "reuse": 0}
        for ordinal, row in enumerate(entries, 1):
            name = row.get("name") if isinstance(row, dict) else None
            if not safe_name(name):
                raise ImportCompatibilityError(f"{model} row {ordinal} has an invalid name.")
            root = identity_model(model, vs)
            key = (root, name)
            if (root, name.casefold()) in indexes:
                raise ImportCompatibilityError(f"{model} row {ordinal} duplicates an object name.", "conflict")
            indexes[(root, name.casefold())] = row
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
            if existing:
                found.add((model, name))
                can_rename = model != "user" or row.get("authentication", "database") in ("database", f"{MIGRATED_AUTH_PREFIX}database")
                if new_name is None or not can_rename:
                    report["conflict_details"].append({
                        "model": model, "name": name, "actions": ["rename"] if can_rename else [],
                    })
                elif not safe_name(new_name) or (model == "service" and new_name.startswith("[")):
                    raise ImportCompatibilityError(f"{model} row {ordinal} has an invalid replacement name.", "conflict")
                elif model == "service":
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
        return report

    # Native exports store group membership on the Group side. Also accept
    # older User.groups, but never silently reconcile disagreeing copies.
    for user, groups in user_memberships.items():
        if isinstance(groups, list):
            for group, users in group_memberships.items():
                if isinstance(users, list) and ((user in users) != (group in groups)):
                    raise ImportCompatibilityError("User and group membership records disagree. Correct the source export.")

    complete_service_renames(rows.get("service", []), preflight_names, renames)
    target_names = set()
    for model, entries in rows.items():
        for ordinal, row in enumerate(entries, 1):
            name = row["name"]
            root = identity_model(model, vs)
            subtype = row.get("type", model)
            if not isinstance(subtype, str) or subtype not in vs.models:
                raise ImportCompatibilityError(f"{model} row {ordinal} uses an unsupported model.", "unsupported")
            if not issubclass(vs.models[subtype], vs.models[model]):
                raise ImportCompatibilityError(f"{model} row {ordinal} uses an unsupported model.", "unsupported")
            if model == "service" and name in SHARED:
                continue
            new_name = renames.get((root, name), name)
            if not safe_name(new_name) or (root, new_name.casefold()) in target_names:
                raise ImportCompatibilityError(f"{model} row {ordinal} has a duplicate or invalid destination name.", "conflict")
            target_names.add((root, new_name.casefold()))
            if new_name != name:
                existing_target = db.query(root, rbac=None, properties=["id"]).filter(vs.models[root].name == new_name).first()
                if existing_target:
                    if name in choices.get(model, {}):
                        report["conflict_details"].append({"model": model, "name": name, "actions": ["rename"]})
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
                access_fields = [*vs.rbac["form_properties"], *(f"{m}_access" for m in vs.rbac["rbac_models"])]
                permissions = {}
                for field in access_fields:
                    if field not in row:
                        continue
                    values = row[field]
                    if field in ("menu", "pages"):
                        allowed = vs.rbac["menu"] if field == "menu" else vs.rbac["all_pages"]
                    elif field in vs.rbac["form_properties"]:
                        allowed = vs.rbac[field]
                    else:
                        allowed = vs.rbac["rbac_models"][field.removesuffix("_access")]
                    if not isinstance(values, list) or any(not isinstance(item, str) or item not in allowed for item in values):
                        raise ImportCompatibilityError(f"Group row {ordinal}: review unsupported permission entries in {field!r} before migrating.", "unsupported")
                    permissions[field] = values
                report["group_policies"].append({
                    "name": row["name"], "permissions": permissions, "members": row.get("users", []),
                    "force_read_access": row.get("force_read_access", False) is True,
                })
            if policy == "definitions_only":
                for prop in row.keys() & vs.private_properties_set:
                    row.pop(prop)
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
        if not prefix and parents.get(name):
            matches = [p for p in parents[name] if name == f"[{p}] {scoped}"]
            if len(matches) != 1:
                raise ImportCompatibilityError("Ambiguous legacy workflow naming. Resolve this conflict on an isolated destination.")
            prefix = f"[{rename(matches[0])}] "
        result = prefix + scoped_renames.get(name, scoped)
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
