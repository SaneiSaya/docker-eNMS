"""Read-only identity checks for workflow edges in full environment exports."""

from collections import Counter, defaultdict
from json import loads
from os import O_NOFOLLOW, O_NONBLOCK, O_RDONLY, fdopen, fstat, getenv, open as os_open
from pathlib import Path
from stat import S_ISREG

from eNMS.import_compatibility import ImportCompatibilityError, SHARED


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


EDGE_RELATIONS = ("workflow", "source", "destination")
EVIDENCE_LIMIT = 262144


def load_staged_orphan_evidence(digest):
    """Only trust evidence staged by the operator outside the export tree."""
    if digest is None:
        return None
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ImportCompatibilityError("Invalid workflow edge archive checksum.")
    directory = Path(getenv("ENMS_MIGRATION_EVIDENCE_DIR", "/run/enms-migration-evidence"))
    path = directory / f"{digest}.json"
    try:
        fd = os_open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        raise ImportCompatibilityError("The staged workflow evidence cannot be read safely.") from None
    with fdopen(fd, "rb") as stream:
        if not S_ISREG(fstat(stream.fileno()).st_mode):
            raise ImportCompatibilityError("Staged workflow evidence must be a regular file.")
        raw = stream.read(EVIDENCE_LIMIT + 1)
    if not raw or len(raw) > EVIDENCE_LIMIT:
        raise ImportCompatibilityError("Staged workflow evidence is empty or too large.")
    try:
        return raw.decode("utf-8")
    except UnicodeError:
        raise ImportCompatibilityError("Staged workflow evidence is not valid UTF-8.") from None


def annotate_unverified_orphan_candidates(report, edges):
    """Empty export fields are candidates, not proof of null backup relationships."""
    edge_review = report.get("workflow_edge_review", {})
    candidates = []
    for conflict in edge_review.get("conflicts", []):
        row = conflict["row"]
        if all(edges[row - 1].get(key) is None
               for field in EDGE_RELATIONS for key in (field, f"{field}_id")):
            candidates.append(row)
    if candidates:
        edge_review["unverified_orphan_candidates"] = candidates



def exclude_verified_orphans(rows, evidence, digest):
    """Validate administrator-supplied backup evidence, never infer an orphan from YAML."""
    original = rows.get("workflow_edge", [])
    if evidence is None or evidence == "":
        return [], list(range(1, len(original) + 1)) if isinstance(original, list) else []
    if isinstance(evidence, str):
        if len(evidence) > EVIDENCE_LIMIT:
            raise ImportCompatibilityError("Workflow orphan evidence is too large.")
        try:
            evidence = loads(evidence)
            if not isinstance(evidence, dict):
                raise ValueError
        except (ValueError, RecursionError):
            raise ImportCompatibilityError("Workflow orphan evidence must be valid JSON.") from None
    if (not digest or not isinstance(evidence, dict)
            or set(evidence) != {"archive_sha256", "edges"}
            or evidence["archive_sha256"] != digest):
        raise ImportCompatibilityError("Workflow orphan evidence does not match this archive.")
    records = evidence["edges"]
    if (not isinstance(original, list) or not isinstance(records, list) or not records
            or len(records) > min(1000, len(original)) or not isinstance(rows.get("service"), list)):
        raise ImportCompatibilityError("Select Services and Workflow edges and supply valid backup evidence.")
    if any(not isinstance(edge, dict) or not isinstance(edge.get("name"), str) for edge in original):
        raise ImportCompatibilityError("Workflow edge identities are malformed; no exclusions are allowed.")
    names = Counter(edge["name"] for edge in original)
    ids = Counter(edge["id"] for edge in original if type(edge.get("id")) is int)
    inverse = []
    for node in rows["service"]:
        if not isinstance(node, dict):
            raise ImportCompatibilityError("Service identities are malformed; no exclusions are allowed.")
        for field in ("edges", "sources", "destinations"):
            if field in node:
                value = node[field]
                if not isinstance(value, list) or any(type(ref) not in (int, str) for ref in value):
                    raise ImportCompatibilityError("An explicit reverse edge reference cannot be verified.")
                inverse.extend(value)
    inverse = set(inverse)
    excluded, positions, evidence_ids = [], set(), set()
    for entry in records:
        if not isinstance(entry, dict) or set(entry) != {"row", "id", "name"}:
            raise ImportCompatibilityError("A workflow orphan evidence entry is malformed.")
        ordinal, ident, name = entry["row"], entry["id"], entry["name"]
        if (type(ordinal) is not int or not 1 <= ordinal <= len(original)
                or type(ident) is not int or not 0 < ident <= 2**53 - 1
                or not isinstance(name, str) or not name or len(name) > 255 or not name.isprintable()
                or ordinal in positions or ident in evidence_ids):
            raise ImportCompatibilityError("Duplicate or invalid workflow orphan evidence identity.")
        edge = original[ordinal - 1]
        if (edge.get("type", "workflow_edge") != "workflow_edge"
                or edge["name"] != name or names[name] != 1 or name in inverse or ident in inverse
                or str(ident) in inverse or ids[ident] > int(edge.get("id") is not None)
                or (edge.get("id") is not None and (type(edge["id"]) is not int or edge["id"] != ident))
                or any(edge.get(key) is not None
                       for field in EDGE_RELATIONS for key in (field, f"{field}_id"))):
            raise ImportCompatibilityError(
                f"Workflow edge row {ordinal} is ambiguous or has relationship evidence; it cannot be excluded.",
                "conflict",
            )
        positions.add(ordinal)
        evidence_ids.add(ident)
        excluded.append({"row": ordinal, "id": ident, "name": name, "reason": "null_workflow_source_destination"})
    retained = [row for row in range(1, len(original) + 1) if row not in positions]
    rows["workflow_edge"] = [original[row - 1] for row in retained]
    return sorted(excluded, key=lambda entry: entry["row"]), retained


def report_orphan_exclusions(report, exclusions, retained):
    if not exclusions:
        return
    edges = report.setdefault("workflow_edge_review", {"conflicts": [], "normalized": 0})
    for conflict in edges["conflicts"]:
        conflict["row"] = retained[conflict["row"] - 1]
    if "unverified_orphan_candidates" in edges:
        edges["unverified_orphan_candidates"] = [
            retained[row - 1] for row in edges["unverified_orphan_candidates"]
        ]
    edges.update(checked=len(retained) + len(exclusions), retained=len(retained), excluded=exclusions)
    counts = report.get("object_counts", {}).get("workflow_edge")
    if counts is not None:
        counts.update(source=edges["checked"], excluded=len(exclusions))
