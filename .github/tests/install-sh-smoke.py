#!/usr/bin/env python3
"""Exercise the actual install.sh using fake Docker and disposable checkouts."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[2]
SECRET_KEYS = {
    "ENMS_DB_ROOT_PASSWORD", "ENMS_DB_PASSWORD", "SCHEDULER_DB_ROOT_PASSWORD",
    "SCHEDULER_DB_PASSWORD", "ENMS_REDIS_PASSWORD", "ENMS_ADMIN_PASSWORD",
    "ENMS_SECRET_KEY", "FERNET_KEY", "SCHEDULER_API_TOKEN",
}
DOCKER = """#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys
args = sys.argv[1:]
with open(os.environ["DOCKER_FIXTURE_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if args == ["compose", "version"]:
    print("Docker Compose version v2.40.0")
elif args == ["compose", "up", "--help"]:
    print("  --wait-timeout int")
elif args[:1] == ["info"]:
    if os.environ.get("DOCKER_FIXTURE_DOWN"):
        sys.exit(1)
    print("x86_64" if args[-1] == "{{.Architecture}}" else Path.cwd())
elif args[:1] == ["ps"] or args[:2] in (["volume", "ls"], ["network", "ls"]):
    if os.environ.get("DOCKER_FIXTURE_STATE") and args[:2] == ["volume", "ls"]:
        print("persisted-data")
elif args[:2] == ["image", "inspect"]:
    print(os.environ.get("DOCKER_FIXTURE_IMAGE_REV", os.environ.get("ENMS_SOURCE_REVISION", "")))
elif args[:1] == ["inspect"]:
    if "org.opencontainers.image.revision" in args[2]:
        print(os.environ.get("DOCKER_FIXTURE_EXISTING_REV", os.environ.get("ENMS_SOURCE_REVISION", "")))
    else:
        print(os.environ.get("DOCKER_FIXTURE_BACKEND", ""))
elif args[:2] == ["compose", "--project-directory"]:
    action = args[7:]
    while action[:1] == ["-f"]:
        assert action[1].endswith(("/deploy/compose.sqlite.yml", "/deploy/compose.registry.yml"))
        action = action[2:]
    if action == ["config", "--quiet"]:
        env_file = Path(args[4])
        values = {k:v for k, _, v in (line.partition("=") for line in env_file.read_text().splitlines())}
        keys = json.loads(os.environ["DOCKER_FIXTURE_KEYS"])
        if not all(values.get(k) for k in keys):
            sys.exit(1)
        if os.environ.get("ENMS_ADMIN_PASSWORD"):
            sys.exit("exported credential overrode .env")
    elif action == ["config", "--format", "json"]:
        print(json.dumps({"services": {"enms": {"image": os.environ["ENMS_REGISTRY_APP_IMAGE"]}, "enms-scheduler": {"image": os.environ["ENMS_REGISTRY_SCHEDULER_IMAGE"]}}}))
    elif action in (["ps", "--all", "--quiet", "enms"], ["ps", "--all", "--quiet", "enms-scheduler"]):
        if "DOCKER_FIXTURE_BACKEND" in os.environ:
            print("fixture-container")
    elif action == ["pull", "enms", "enms-scheduler"]:
        if os.environ.get("DOCKER_FIXTURE_PULL_FAIL"):
            sys.exit(1)
    elif action[:1] == ["up"]:
        if os.environ.get("DOCKER_FIXTURE_UNHEALTHY"):
            sys.exit(1)
    elif action == ["exec", "-T", "enms", "python", "-m", "flask", "--app", "eNMS.server:server", "demo-import"]:
        if os.environ.get("DOCKER_FIXTURE_DEMO_FAILURE"):
            sys.exit(1)
    elif action == ["port", "enms", "5000"]:
        print("127.0.0.1:5000")
    else:
        sys.exit("unexpected docker compose action: " + repr(action))
else:
    sys.exit("unexpected docker action: " + repr(args))
"""
DF = """#!/bin/sh
printf '%s\\n' 'Filesystem 1024-blocks Used Available Capacity Mounted on' 'fixture 99999999 0 99999999 0% /'
"""


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="enms-install-test-")
        self.addCleanup(self.temporary.cleanup)
        parent = Path(self.temporary.name)
        self.checkout = parent / "Test_Install"
        self.checkout.mkdir()
        self.fixture_bin = parent / "bin"
        self.fixture_bin.mkdir()
        self.log = parent / "docker.log"
        self.dotenv = self.checkout / ".env"
        shutil.copy2(SOURCE / "install.sh", self.checkout / "install.sh")
        shutil.copy2(SOURCE / ".env.example", self.checkout / ".env.example")
        (self.checkout / "docker-compose.yml").write_text("services: {}\n")
        (self.checkout / "deploy").mkdir()
        (self.checkout / "deploy/compose.sqlite.yml").write_text("services: {}\n")
        (self.checkout / "deploy/compose.registry.yml").write_text("services: {}\n")
        (self.checkout / "setup").mkdir()
        (self.checkout / "setup" / "settings.json").write_text('{"app":{"version":"4.6.5"}}')
        for name, script in (("docker", DOCKER), ("df", DF)):
            path = self.fixture_bin / name
            path.write_text(script)
            path.chmod(0o755)
        self.git("init", "--quiet")
        self.git("add", ".")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit",
                 "--quiet", "--no-gpg-sign", "-m", "Test fixture")
        self.revision = self.git("rev-parse", "HEAD", capture_output=True).stdout.strip()

    def git(self, *args, **kwargs):
        return subprocess.run(["git", *args], cwd=self.checkout, check=True, text=True, **kwargs)

    def install(self, *args, **fixture):
        env = {k:v for k, v in os.environ.items() if not k.startswith(("DOCKER_", "COMPOSE_"))}
        env.update(
            PATH=f"{self.fixture_bin}{os.pathsep}{os.environ['PATH']}",
            DOCKER_FIXTURE_LOG=str(self.log),
            DOCKER_FIXTURE_KEYS=json.dumps(sorted(SECRET_KEYS)),
            **fixture,
        )
        return subprocess.run(["bash", str(self.checkout / "install.sh"), *args], cwd=self.temporary.name,
                              capture_output=True, text=True, env=env, timeout=15)

    def commands(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def compose_actions(self):
        actions = []
        for args in self.commands():
            if args[:2] != ["compose", "--project-directory"]:
                continue
            action = args[7:]
            while action[:1] == ["-f"]:
                action = action[2:]
            actions.append(action)
        return actions

    def test_clean_install_and_idempotent_rerun(self):
        first = self.install(ENMS_ADMIN_PASSWORD="must-not-be-used")
        self.assertEqual(first.returncode, 0, first.stderr)
        saved = self.dotenv.read_bytes()
        values = dict(line.split("=", 1) for line in saved.decode().splitlines()
                      if line and not line.startswith("#"))
        self.assertEqual(stat.S_IMODE(self.dotenv.stat().st_mode), 0o600)
        self.assertEqual(values["COMPOSE_PROJECT_NAME"], "test_install")
        self.assertEqual(len({values[key] for key in SECRET_KEYS}), len(SECRET_KEYS))
        self.assertRegex(values["FERNET_KEY"], r"^[A-Za-z0-9_-]{43}=$")
        for key in SECRET_KEYS - {"FERNET_KEY"}:
            self.assertRegex(values[key], r"^[a-f0-9]{64}$")
        for key in SECRET_KEYS:
            self.assertNotIn(values[key], first.stdout + first.stderr)
        self.assertIn(self.revision, first.stdout)
        self.assertIn("http://127.0.0.1:5000", first.stdout)
        self.assertFalse(any(action[0] == "exec" for action in self.compose_actions()))
        second = self.install()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.dotenv.read_bytes(), saved)

    def test_demo_runs_only_after_healthy(self):
        result = self.install("--demo")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([a[0] for a in self.compose_actions()], ["config", "ps", "up", "exec", "port"])
        self.assertIn("--wait", self.compose_actions()[2])

    def test_unhealthy_stack_keeps_secrets_and_skips_demo(self):
        result = self.install("--demo", DOCKER_FIXTURE_UNHEALTHY="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(self.dotenv.exists())
        self.assertFalse(any(action[0] == "exec" for action in self.compose_actions()))

    def test_missing_env_with_existing_state_refuses_regeneration(self):
        result = self.install(DOCKER_FIXTURE_STATE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already has state", result.stderr)
        self.assertFalse(self.dotenv.exists())
        self.assertEqual(self.compose_actions(), [])

    def test_incomplete_env_is_preserved(self):
        original = b"# intentionally incomplete synthetic fixture\n"
        self.dotenv.write_bytes(original)
        self.dotenv.chmod(0o600)
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.dotenv.read_bytes(), original)
        self.assertEqual(self.compose_actions(), [["config", "--quiet"]])

    def test_sqlite_backend_is_persisted_and_does_not_touch_secrets(self):
        first = self.install("--app-db", "sqlite", "--demo")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("ENMS_APP_DB_BACKEND=sqlite", self.dotenv.read_text())
        saved = self.dotenv.read_bytes()
        self.assertTrue(any("compose.sqlite.yml" in " ".join(args) for args in self.commands()))
        rerun = self.install(DOCKER_FIXTURE_BACKEND="sqlite")
        self.assertEqual(rerun.returncode, 0, rerun.stderr)
        rejected = self.install("--app-db", "mariadb")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("refusing to change", rejected.stderr)
        self.assertEqual(self.dotenv.read_bytes(), saved)

    def test_installer_refuses_to_restart_isolated_acceptance(self):
        first = self.install()
        self.assertEqual(first.returncode, 0, first.stderr)
        original = self.dotenv.read_bytes()
        self.log.unlink()
        rejected = self.install(DOCKER_FIXTURE_BACKEND="acceptancesqlite")
        self.assertEqual(self.dotenv.read_bytes(), original)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("isolated acceptance", rejected.stderr)
        self.assertFalse(any(action[0] == "up" for action in self.compose_actions()))

    def test_docker_unavailable_stops_before_creating_env(self):
        result = self.install(DOCKER_FIXTURE_DOWN="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Docker Engine is unavailable", result.stderr)
        self.assertFalse(self.dotenv.exists())

    def registry_manifest(self, **changes):
        manifest = {
            "schema_version": 1, "version": "4.6.5", "revision": "a"*40,
            "platform": "linux/amd64",
            "app_image": "ghcr.io/saneisaya/docker-enms@sha256:" + "b"*64,
            "scheduler_image": "ghcr.io/saneisaya/docker-enms-scheduler@sha256:" + "c"*64,
        }
        manifest.update(changes)
        (self.checkout / "enms-release.json").write_text(json.dumps(manifest))

    def test_registry_install_archive_and_reuse(self):
        self.registry_manifest()
        shutil.rmtree(self.checkout / ".git")
        first = self.install("--registry")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("ENMS_APP_DB_BACKEND=sqlite", self.dotenv.read_text())
        actions = self.compose_actions()
        self.assertIn(["pull", "enms", "enms-scheduler"], actions)
        up = next(a for a in actions if a[0] == "up")
        self.assertIn("--no-build", up)
        self.assertNotIn("--build", up)
        saved = self.dotenv.read_bytes()
        second = self.install("--registry", DOCKER_FIXTURE_BACKEND="sqlite")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.dotenv.read_bytes(), saved)

    def test_registry_refuses_mutable_or_mismatched_manifest(self):
        self.registry_manifest(app_image="ghcr.io/saneisaya/docker-enms:latest")
        bad = self.install("--registry")
        self.assertNotEqual(bad.returncode, 0)
        self.assertFalse(self.dotenv.exists())
        self.assertFalse(any(a[0] == "up" for a in self.compose_actions()))

    def test_registry_refuses_changed_release_and_bad_image_label(self):
        self.registry_manifest()
        first = self.install("--registry")
        self.assertEqual(first.returncode, 0, first.stderr)
        saved = self.dotenv.read_bytes()
        self.log.unlink()
        changed = self.install("--registry", DOCKER_FIXTURE_BACKEND="sqlite",
                               DOCKER_FIXTURE_EXISTING_REV="f"*40)
        self.assertNotEqual(changed.returncode, 0)
        self.assertFalse(any(a[0] in ("pull", "up") for a in self.compose_actions()))
        self.log.unlink()
        bad = self.install("--registry", DOCKER_FIXTURE_IMAGE_REV="f"*40)
        self.assertNotEqual(bad.returncode, 0)
        self.assertFalse(any(a[0] == "up" for a in self.compose_actions()))
        self.assertEqual(self.dotenv.read_bytes(), saved)

    def test_registry_can_explicitly_choose_mariadb(self):
        self.registry_manifest()
        result = self.install("--registry", "--app-db", "mariadb")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ENMS_APP_DB_BACKEND=mariadb", self.dotenv.read_text())
        self.assertFalse(any("compose.sqlite.yml" in " ".join(args) for args in self.commands()))

    def test_registry_download_failure_does_not_start_services(self):
        self.registry_manifest()
        result = self.install("--registry", DOCKER_FIXTURE_PULL_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(a[0] == "up" for a in self.compose_actions()))
        self.assertTrue(self.dotenv.exists())


if __name__ == "__main__":
    unittest.main()
