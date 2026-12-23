"""Fail when the displayed/package version and server release version drift."""

import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[2]


def read_json(path):
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


server = read_json(ROOT / "setup" / "settings.json")["app"]["version"]
package = read_json(ROOT / "package.json")["version"]
versions = {
    "setup/settings.json (server and migration exports)": server,
    "package.json (UI and npm metadata)": package,
}
for name in ("package-lock.json", "npm-shrinkwrap.json"):
    path = ROOT / name
    if path.is_file():
        lock = read_json(path)
        versions[name] = lock.get("version")
        if "packages" in lock:
            versions[f"{name}:packages['']"] = lock["packages"].get("", {}).get("version")

if not isinstance(server, str) or not re.fullmatch(r"4\.6\.(?:0|[1-9][0-9]*)", server):
    raise SystemExit(f"Expected a 4.6.x server version, got {server!r}.")
mismatches = [f"{source}: {version!r}" for source, version in versions.items() if version != server]
if mismatches:
    raise SystemExit(f"Version mismatch (expected {server}): " + "; ".join(mismatches))
print(f"Version metadata is consistent: eNMS {server}.")
