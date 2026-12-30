"""Upgrade a stock running r1 registry installation in its original directory."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

R1 = "df560a837ac1f7884ff14f8d9021935624d2a052"
HERE = Path(__file__).resolve().parent
OVERLAY = "deploy/compose.registry.yml"
FILES = (OVERLAY, "enms-release.json", "README.txt")
SERVICES = ("enms", "enms-scheduler")


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def manifest(path):
    data = json.loads(path.read_text())
    require(data["version"] == "4.6.5" and data["platform"] == "linux/amd64"
            and data["schema_version"] == 1 and re.fullmatch("[a-f0-9]{40}", data["revision"]),
            "Invalid release metadata")
    for key, suffix in (("app_image", ""), ("scheduler_image", "-scheduler")):
        require(re.fullmatch("ghcr[.]io/saneisaya/docker-enms" + suffix +
                             "@sha256:[0-9a-f]{64}", data[key]), "Invalid image reference")
    return data


def replace(source, dest):
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
        tmp.write(source.read_bytes())
    os.replace(tmp.name, dest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installation", type=Path)
    parser.add_argument("--apply", action="store_true", help="Apply after backing up and draining jobs")
    parser.add_argument("--rollback", action="store_true")
    args = parser.parse_args()
    root = args.installation.resolve(strict=True)
    require(root != HERE and root.is_dir(), "Extract r2 separately")
    os.umask(0o077)
    lock = os.open(root, os.O_RDONLY)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    for name in (*FILES, ".env", "docker-compose.yml", "deploy/compose.sqlite.yml", "install.sh"):
        path = root / name
        require(path.is_file() and path.resolve() == path, "Missing or linked file: " + name)
    for name in ("docker-compose.yml", "deploy/compose.sqlite.yml", "install.sh"):
        require((root / name).read_bytes() == (HERE / name).read_bytes(), "Custom installation: " + name)
    envfile = root / ".env"
    require(envfile.stat().st_uid == os.geteuid() and envfile.stat().st_mode & 0o777 == 0o600, "Protect .env with chmod 600")
    original = envfile.read_bytes()
    def setting(key):
        matches = re.findall("^" + key + "=(.*)$", original.decode(), re.M)
        require(len(matches) == 1, "Invalid setting: " + key)
        return matches[0]
    backend = setting("ENMS_APP_DB_BACKEND")
    project = setting("COMPOSE_PROJECT_NAME")
    require(backend in ("sqlite", "mariadb") and re.fullmatch("[a-z0-9][a-z0-9_-]*", project),
            "Invalid backend or project")
    old = manifest(HERE / "r1-release.json")
    new = manifest(HERE / "enms-release.json")
    require(old["revision"] == R1 and new["revision"] != R1, "Wrong release pair")
    current = manifest(root / "enms-release.json")
    target = old if args.rollback else new
    require(current in (old, new), "Only the bundled r1/r2 pair is supported")
    backup = root / ".before-r2"
    require(not backup.is_symlink(), "Invalid backup path")
    source = backup if args.rollback else HERE
    env = {k: v for k, v in os.environ.items() if k in
           ("HOME", "PATH", "DOCKER_CONFIG", "XDG_RUNTIME_DIR", "DOCKER_HOST", "DOCKER_CONTEXT",
            "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH", "SSH_AUTH_SOCK")}
    def read(*cmd):
        return subprocess.check_output(cmd, cwd=root, env=env, text=True).strip()
    compose = ["docker", "compose", "-p", project, "--project-directory", str(root),
               "--env-file", str(envfile), "-f", "docker-compose.yml"]
    if backend == "sqlite":
        compose += ["-f", "deploy/compose.sqlite.yml"]
    compose += ["-f", OVERLAY]
    def verify(data):
        config = json.loads(read(*compose, "config", "--format", "json"))
        images = dict(zip(SERVICES, ("app_image", "scheduler_image")))
        dependencies = ["scheduler-db", "redis"] + (["db"] if backend == "mariadb" else [])
        for service in [*SERVICES, *dependencies]:
            key = images.get(service)
            spec = config["services"][service]
            if key:
                require(spec["image"] == data[key] and not spec.get("build"), "Unexpected image")
            cid = read(*compose, "ps", "-q", service)
            require(len(cid.splitlines()) == 1, "Expected one running " + service)
            container = json.loads(read("docker", "inspect", cid))[0]
            labels = container["Config"]["Labels"]
            require(labels["com.docker.compose.project.working_dir"] == str(root)
                    and labels["com.docker.compose.project.config_files"].split(",") ==
                    [str(root / compose[i+1]) for i, x in enumerate(compose) if x == "-f"]
                    and container["State"]["Health"]["Status"] == "healthy"
                    and (not key or (container["Config"]["Image"] == data[key]
                        and labels["org.opencontainers.image.revision"] == data["revision"])),
                    "Unexpected deployment, overlay, health or revision: " + service)
            require(not key or container["Image"] == read("docker", "image", "inspect", "-f", "{{.Id}}", data[key]),
                    "Local rollback image mismatch")
            mounts = {m["Destination"]: m.get("Name") for m in container["Mounts"]}
            for volume in spec.get("volumes", []):
                require(volume["type"] == "volume" and
                        mounts.get(volume["target"]) == config["volumes"][volume["source"]]["name"],
                        "Unsupported or changed mount")
        require(envfile.read_bytes() == original, ".env changed")
    verify(current)
    if current == target:
        print("Already healthy on requested revision")
        return
    require(manifest(source / "enms-release.json") == target, "Wrong backup manifest")
    print(project, backend, current["revision"], "->", target["revision"])
    if not args.apply:
        print("Preflight passed. No changes made.")
        return
    for image in (target["app_image"], target["scheduler_image"]):
        if not args.rollback:
            subprocess.run(["docker", "pull", image], env=env, check=True)
        require(read("docker", "image", "inspect", "-f",
                     '{{index .Config.Labels "org.opencontainers.image.revision"}}', image)
                == target["revision"], "Unexpected target image revision")
    if not args.rollback and not backup.exists():
        with tempfile.TemporaryDirectory(dir=root) as staging:
            for name in FILES:
                dest = Path(staging) / name
                dest.parent.mkdir(exist_ok=True)
                shutil.copyfile(root / name, dest)
            shutil.copyfile(envfile, Path(staging) / ".env")
            shutil.copytree(staging, backup)
    if not args.rollback:
        require(all((backup / n).read_bytes() == (root / n).read_bytes() for n in FILES),
                "Existing rollback backup differs")
    verify(current)
    def switch(folder, data):
        for name in FILES:
            replace(folder / name, root / name)
        subprocess.run(compose + ["up", "-d", "--no-deps", "--no-build", "--pull", "never",
                       "--wait", "--wait-timeout", "240", *SERVICES], cwd=root, env=env, check=True)
        verify(data)
    try:
        switch(source, target)
    except BaseException:
        print("Switch failed. Restoring previous images and metadata.")
        switch(HERE if args.rollback else backup, current)
        raise
    print("Verified healthy", target["revision"])


if __name__ == "__main__":
    main()
