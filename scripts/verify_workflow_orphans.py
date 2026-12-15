#!/usr/bin/env python3
"""Verify disconnected workflow edges against a standalone source SQLite backup."""
import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from os import chmod, link, unlink
from pathlib import Path
import runpy
import sqlite3
import sys
from tempfile import NamedTemporaryFile

RELATIONS = ("workflow", "source", "destination")
RELATION_KEYS = (*RELATIONS, *(f"{key}_id" for key in RELATIONS))
LIMIT = 32 * 1024 * 1024


def verify(conn, rows, digest):
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Invalid workflow edge list.")
    names = Counter(row.get("name") for row in rows if isinstance(row.get("name"), str))
    counts, verified = Counter(), []
    for ordinal, row in enumerate(rows, 1):
        name = row.get("name")
        if (not isinstance(name, str) or not name or len(name) > 255 or not name.isprintable()
                or names[name] != 1 or row.get("type", "workflow_edge") != "workflow_edge"):
            counts["invalid_or_nonunique_archive_identity"] += 1
            continue
        matches = conn.execute(
            "SELECT id, subtype, workflow_id, source_id, destination_id "
            "FROM workflow_edge WHERE name COLLATE BINARY = ? LIMIT 2", (name,)
        ).fetchall()
        if len(matches) != 1:
            counts["missing_or_nonunique_backup_name"] += 1
            continue
        edge_id, subtype, owner, source, destination = matches[0]
        if (type(edge_id) is not int or not 0 < edge_id <= 2**53 - 1 or not isinstance(subtype, str) or not subtype
                or subtype != row.get("subtype")
                or (row.get("id") is not None and (type(row["id"]) is not int or row["id"] != edge_id))):
            counts["identity_mismatch"] += 1
            continue
        if owner is not None:
            counts["owned"] += 1
            continue
        pattern = f'owner_null_source_{"null" if source is None else "set"}_destination_{"null" if destination is None else "set"}'
        counts[pattern] += 1
        if source is not None or destination is not None:
            continue
        if any(row.get(key) is not None for key in RELATION_KEYS):
            counts["archive_not_fully_detached"] += 1
            continue
        verified.append({"row": ordinal, "id": edge_id, "name": name})
    counts["verified"] = len(verified)
    return counts, {"archive_sha256": digest, "edges": verified}


def require_standalone(backup):
    if not backup.is_file() or any(
        p.exists() and (not p.is_file() or p.stat().st_size)
        for p in (Path(str(backup) + suffix) for suffix in ("-wal", "-shm", "-journal"))
    ):
        raise ValueError("Use a standalone backup without nonempty SQLite sidecars.")


def stage_evidence(directory, manifest):
    """Write the verifier result atomically without replacing previous evidence."""
    if not manifest["edges"]:
        raise ValueError("No completely disconnected edges were verified; no evidence staged.")
    directory = directory.resolve(strict=True)
    target = directory / f"{manifest['archive_sha256']}.json"
    payload = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > 262144 or len(manifest["edges"]) > 1000:
        raise ValueError("Verified evidence exceeds the migration Review limit.")
    with NamedTemporaryFile(dir=directory, prefix=".workflow-evidence-", delete=False) as out:
        temporary = out.name
        try:
            out.write(payload)
            out.flush()
            chmod(temporary, 0o600)
            try:
                link(temporary, target)
            except FileExistsError:
                if (target.is_symlink() or not target.is_file()
                        or target.stat().st_size != len(payload) or target.read_bytes() != payload):
                    raise ValueError("Different evidence already exists. Keep it and use a new staging directory.") from None
        finally:
            unlink(temporary)
    return target


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("backup", type=Path)
    cli.add_argument("workflow_edges", type=Path)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--manifest", action="store_true", help="Print private verification JSON to stdout")
    mode.add_argument("--stage", type=Path, metavar="PROTECTED_DIRECTORY",
                      help="Stage evidence for automatic matching during migration Review")
    args = cli.parse_args()
    try:
        backup = args.backup.resolve(strict=True)
        require_standalone(backup)
        with args.workflow_edges.open("rb") as stream:
            raw = stream.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError("Workflow edge YAML exceeds migration size limit.")
        loader = Path(__file__).resolve().parents[1] / "eNMS" / "migration_yaml.py"
        from yaml import YAMLError
        try:
            rows = runpy.run_path(str(loader))["load_migration_yaml"](raw)
        except (YAMLError, UnicodeError, RecursionError):
            raise ValueError("Could not safely read workflow edge YAML.") from None
        with closing(sqlite3.connect(backup.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            conn.execute("PRAGMA query_only=ON")
            counts, manifest = verify(conn, rows, sha256(raw).hexdigest())
        require_standalone(backup)
        staged = stage_evidence(args.stage, manifest) if args.stage else None
    except ValueError as exc:
        cli.exit(2, f"Verification refused: {exc}\n")
    except (OSError, sqlite3.Error, ImportError):
        cli.exit(2, "Could not open or verify the SQLite backup and archive.\n")
    output = sys.stderr if args.manifest else sys.stdout
    print(f"Reviewed {len(rows)} archive rows.", file=output)
    for key, count in sorted(counts.items()):
        print(f"{key}: {count}", file=output)
    if staged:
        print(f"Staged private evidence: {staged.name}", file=output)
    if args.manifest:
        print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
