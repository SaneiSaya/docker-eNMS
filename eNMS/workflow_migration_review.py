"""Read-only identity checks for workflow edges in full environment exports."""

from collections import defaultdict

from eNMS.import_compatibility import SHARED


def display_reference(value):
    if type(value) is int or value is None:
        return value
    if isinstance(value, str) and len(value) <= 255 and value.isprintable():
        return value
    return "[invalid reference]"


def review_workflow_edges(rows):
    """Resolve only exact names or corroborated exported IDs, never target IDs."""
    nodes = {row["name"]: row for row in rows.get("service", [])}
    by_id, by_scope, by_case = defaultdict(list), defaultdict(list), defaultdict(list)
    for name, row in nodes.items():
        if type(row.get("id")) is int and row["id"] > 0:
            by_id[row["id"]].append(name)
        if isinstance(row.get("scoped_name"), str):
            by_scope[row["scoped_name"]].append(name)
        by_case[name.casefold()].append(name)

    conflicts, normalized, topology = [], [], {}
    edges = rows.get("workflow_edge", [])
    for ordinal, edge in enumerate(edges, 1):
        evidence = {
            "row": ordinal, "name": display_reference(edge["name"]),
            "id": display_reference(edge.get("id")),
            "subtype": display_reference(edge.get("subtype")),
            "references": {
                field: {"value": display_reference(edge.get(field)),
                        "id": display_reference(edge.get(f"{field}_id"))}
                for field in ("workflow", "source", "destination")
            },
            "problems": [],
        }
        problems = evidence["problems"]

        def problem(field, reason, candidates=()):
            problems.append({
                "field": field, "reason": reason,
                "candidates": [display_reference(name) for name in sorted(set(candidates))[:12]],
            })

        def resolve(field):
            raw, explicit_id = edge.get(field), edge.get(f"{field}_id")
            if type(raw) is int:
                if explicit_id is not None and (type(explicit_id) is not int or explicit_id != raw):
                    problem(field, "reference_id_mismatch")
                    return
                raw, explicit_id = None, raw
            has_name = raw is not None and raw != ""
            resolved_id = None
            if explicit_id is not None:
                if type(explicit_id) is not int or explicit_id <= 0:
                    problem(field, "invalid_reference")
                    return
                matches = by_id.get(explicit_id, [])
                if len(matches) != 1:
                    problem(field, "ambiguous_id" if matches else "missing_id", matches)
                    return
                resolved_id = matches[0]
            if not has_name and resolved_id is None:
                problem(field, "absent_reference")
                return
            if has_name and not isinstance(raw, str):
                problem(field, "invalid_reference")
                return
            if has_name and resolved_id is not None and raw != resolved_id:
                problem(field, "reference_id_mismatch", [resolved_id])
                return
            target = raw if has_name else resolved_id
            if target not in nodes and not (field != "workflow" and target in SHARED):
                suggestions = [*by_case.get(target.casefold(), []), *by_scope.get(target, [])]
                problem(field, "noncanonical_name" if suggestions else "missing_name", suggestions)
                return
            return target

        owner, source, destination = (resolve(field) for field in ("workflow", "source", "destination"))
        if owner and nodes[owner].get("type") != "workflow":
            problem("workflow", "not_workflow")
            owner = None
        if owner:
            parent = nodes[owner]
            members = parent.get("services")
            if not isinstance(members, list) or any(not isinstance(name, str) for name in members):
                problem("workflow", "invalid_membership")
            else:
                for field, endpoint in (("source", source), ("destination", destination)):
                    if endpoint and endpoint not in members:
                        problem(field, "outside_workflow")
            if "edges" in parent and (
                not isinstance(parent["edges"], list) or edge["name"] not in parent["edges"]
            ):
                problem("workflow", "inverse_mismatch")
            for field, endpoint, inverse in (
                ("source", source, "destinations"), ("destination", destination, "sources"),
            ):
                record = nodes.get(endpoint, {})
                if inverse in record and (
                    not isinstance(record[inverse], list) or edge["name"] not in record[inverse]
                ):
                    problem(field, "inverse_mismatch")
        if owner and source and destination and isinstance(edge.get("subtype"), str):
            key = (owner, source, destination, edge["subtype"])
            if key in topology:
                problem("edge", "duplicate_path", [topology[key]])
            else:
                topology[key] = edge["name"]
        if problems:
            conflicts.append(evidence)
        elif any(edge.get(field) != canonical for field, canonical in
                 zip(("workflow", "source", "destination"), (owner, source, destination))):
            normalized.append((edge, owner, source, destination))
    if not conflicts:
        for edge, owner, source, destination in normalized:
            edge.update(workflow=owner, source=source, destination=destination)
    return {"checked": len(edges), "conflicts": conflicts,
            "normalized": len(normalized) if not conflicts else 0}
