"""Exercise the application service methods with isolated Ansible subprocesses."""
import ast
import os
import shutil
import subprocess
import sys
from secrets import token_hex
from ansible.parsing.vault import VaultLib, VaultSecret
from contextlib import ExitStack
from unittest.mock import patch
from pathlib import Path
from json import dumps, loads
from os import environ
from shlex import split
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from subprocess import PIPE, DEVNULL
from unittest.mock import Mock
from runpy import run_path

reports = run_path(str(Path(__file__).resolve().parents[2] / "eNMS/standard_reports.py"))
collect_reports = reports["collect_reports"]
render_standard_report = reports["render_standard_report"]

source = Path("eNMS/models/services/miscellaneous/ansible_playbook.py").read_text()
methods = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.FunctionDef)
           and n.name in ("anonymous_input", "encrypted_extra_input", "job", "parse_ansible_output")]
exec(compile(ast.Module(body=methods, type_ignores=[]), "service", "exec"))
service = NS(parse_ansible_output=lambda *args: parse_ansible_output(None, *args))
with TemporaryDirectory() as folder:
    vs = NS(playbook_path=folder)
    Path(folder, "demo.yml").write_text("---\n")
    run = NS(arguments="-i localhost, -c local", pass_device_properties=False,
             playbook_path="/demo.yml", options={}, sub=lambda value, _: value, log=Mock())
    invoke = Mock(return_value=NS(returncode=0, stdout="inventory result"))
    assert job(service, run)["result"] == "inventory result"
    run.credentials, run.arguments, run.named_credential = "object", "", True
    run.get_credentials = Mock(return_value={"username": "test", "openssh_key": "fixture"})
    device = NS(ip_address="192.0.2.10")
    paths = []

    def invoke(cmd, **kwargs):
        if cmd[0] == "ssh-keygen":
            return NS(returncode=0)
        variables = Path(cmd[cmd.index("-e") + 1][1:])
        label, script = cmd[cmd.index("--vault-id") + 1].split("@", 1)
        client = Path(script)
        secret = subprocess.check_output([script]).strip()
        ciphertext = variables.read_bytes()
        assert ciphertext.startswith(b"$ANSIBLE_VAULT;")
        assert b"fixture-password" not in ciphertext and b"ansible_user" not in ciphertext
        assert secret not in ciphertext
        assert secret.decode() not in client.read_text()
        values = loads(VaultLib([(label, VaultSecret(secret))]).decrypt(ciphertext))
        current = [variables]
        if "ansible_ssh_private_key_file" in values:
            key = Path(values["ansible_ssh_private_key_file"])
            assert key.read_text() == "fixture\n"
            assert str(key).startswith(f"/proc/{os.getpid()}/fd/")
            assert "memfd:enms-" in os.readlink(key)
            current.append(key)
        else:
            assert values["ansible_password"] == "fixture-password"
        paths.extend(current + [client])
        assert all(p.stat().st_mode & 0o777 == 0o600 for p in current)
        assert client.stat().st_mode & 0o777 == 0o700
        assert kwargs["env"]["ANSIBLE_STDOUT_CALLBACK"] == "ansible.posix.json"
        assert "fixture" not in str(cmd)
        data = {"stats": {"lab": {"ok": 1}}, "plays": [{"tasks": [
            {"task": {"name": "Display health information"},
             "hosts": {"lab": {"msg": {"reboot_required": True}}}}]}]}
        return NS(returncode=0, stdout=dumps(data), stderr="")
    record = job(service, run, device)
    assert record["success"] and paths and all(not p.exists() for p in paths)
    assert "REBOOT REQUIRED" in render_standard_report("health", "Health", [record])
    run.get_credentials = Mock(return_value={"username": "test", "password": "fixture-password"})
    assert job(service, run, device)["success"]
    assert all(not p.exists() for p in paths)
    with patch.object(os, "memfd_create", side_effect=OSError("fixture")):
        assert not job(service, run, device)["success"]
    assert all(not p.exists() for p in paths)
    run.options = {"ansible_user": "override"}
    assert not job(service, run, device)["success"]
print("Ansible service checks passed")

# Exercise the actual subprocess interfaces, not only the mocked invocation.
# This runner never contacts an external host and all values are synthetic.
with TemporaryDirectory() as folder:
    key = Path(folder, "fixture")
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
                   check=True, stdout=DEVNULL, stderr=DEVNULL)
    public = key.with_suffix(".pub").read_text().split()[:2]
    with ExitStack() as inputs:
        key_path = anonymous_input(inputs, "enms-fixture-key", key.read_text())
        assert subprocess.check_output(
            ["ssh-keygen", "-y", "-P", "", "-f", str(key_path)], text=True
        ).split()[:2] == public
    assert not key_path.exists()
    key.unlink()
    executable = shutil.which("ansible-playbook")
    if "--require-real-ansible" in sys.argv:
        assert executable, "The built application image must include Ansible"
    if executable:
        playbook = Path(folder, "check.yml")
        playbook.write_text(
            "- hosts: localhost\n  gather_facts: false\n  tasks:\n"
            "    - ansible.builtin.assert:\n        that: fixture_value == 'expected'\n"
            "      no_log: false\n"
        )
        with ExitStack() as inputs:
            label, client, vars_path = encrypted_extra_input(inputs, {"fixture_value": "expected"})
            assert b"expected" not in vars_path.read_bytes()
            config = Path(folder, "ansible.cfg")
            config.write_text("[defaults]\n")
            result = subprocess.run(
                [executable, "-i", "localhost,", "-c", "local",
                 "--vault-id", f"{label}@{client}", "-e", "@" + str(vars_path), str(playbook)],
                cwd=folder, capture_output=True, text=True, timeout=30,
                env={**environ, "ANSIBLE_CONFIG": str(config), "HOME": folder,
                     "ANSIBLE_LOCAL_TEMP": str(Path(folder, "local")),
                     "ANSIBLE_REMOTE_TEMP": str(Path(folder, "remote"))},
            )
            assert result.returncode == 0, ("Synthetic Ansible fixture failed:\n" + result.stdout + "\n" + result.stderr)
        assert not vars_path.exists() and not client.exists()
        print("Real Ansible encrypted extra-variable check passed")
    print("Real SSH key validation passed")


# Regression: a successful Ansible callback and aggregate result must not
# leave Run.success at its default False. Exercise the real finalization
# method in isolation, then check the persisted flag in full-stack CI.
from collections import defaultdict
from datetime import datetime
from traceback import format_exc

runner_source = Path("eNMS/runner.py").read_text()
start = next(n for n in ast.walk(ast.parse(runner_source))
             if isinstance(n, ast.FunctionDef) and n.name == "start_run")
exec(compile(ast.Module(body=[start], type_ignores=[]), "runner", "exec"))

for scheduled in (False, True):
    for outcome in (False, True):
        for is_main in (False, True):
            vs = NS(service_run_count=defaultdict(int), custom=NS(run_post_processing=Mock()))
            env = NS(redis_queue=False)
            db = NS(session=Mock())
            task = NS(frequency=4, crontab_expression=None, is_active=True) if scheduled else None
            main_run = NS(success=False, task=task, status="Running", get_state=lambda: {})
            runner = NS(
                id=1, service=NS(id=1, report=False, get_properties=lambda **_: {}),
                runtime="fixture", init_state=Mock(), write_state=Mock(),
                device_run=lambda: {"success": outcome}, log=Mock(),
                update_pools_after_running=False, get=lambda _: False,
                is_main_run=is_main, main_run=main_run, stop=False,
                close_remaining_connections=Mock(), has_result=False,
                iteration_devices=False, target_devices=[],
            )
            main_run.trigger = "Scheduler" if scheduled else "Regular Run"
            def save_result(results, **kwargs):
                assert results["success"] == outcome
                if is_main:
                    assert main_run.success == outcome
                return results
            runner.create_result = save_result
            start_run(runner)
            assert runner.results["success"] == outcome
            assert main_run.success == (outcome if is_main else False)
            assert main_run.status == ("Completed" if is_main else "Running")
print("Run status finalization checks passed")
