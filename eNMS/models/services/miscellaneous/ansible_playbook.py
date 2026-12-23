from json import dumps, loads
from os import environ
from contextlib import ExitStack
from tempfile import TemporaryDirectory
from secrets import token_hex
import os
from pathlib import Path
from shlex import split
from sqlalchemy.orm import relationship
from subprocess import run as invoke, DEVNULL, PIPE
from sqlalchemy import Boolean, ForeignKey, Integer

from eNMS.database import db
from eNMS.forms import ServiceForm
from eNMS.fields import (
    BooleanField,
    DictField,
    HiddenField,
    InstanceField,
    SelectField,
    StringField,
)
from eNMS.models.automation import Service
from eNMS.variables import vs
from eNMS.standard_reports import collect_reports


def anonymous_input(resources, label, content):
    """Expose an anonymous Linux memory file to Ansible/OpenSSH until job exit.

    A procfs path naming the parent process lets subprocesses reopen the
    input even when they do not inherit descriptors. No persistent pathname
    or plaintext temporary file is created. Fail closed if unavailable.
    """
    fd = os.memfd_create(label, os.MFD_CLOEXEC)
    resources.callback(os.close, fd)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as stream:
        stream.write(content)
    os.lseek(fd, 0, os.SEEK_SET)
    return Path(f"/proc/{os.getpid()}/fd/{fd}")


def encrypted_extra_input(resources, values):
    """Ansible 2.19 can resolve procfs symlinks before opening extra-vars.

    Use the documented Vault format for the pathname-based loader instead.
    The per-run decryption key is held only in an anonymous owner-only input;
    the helper script carries only the descriptor pathname, never the key.
    """
    from ansible.parsing.vault import VaultLib, VaultSecret

    directory = Path(resources.enter_context(TemporaryDirectory(prefix="enms-vault-")))
    password = token_hex(32)
    vault_id = "enms-runtime-" + token_hex(8)
    password_path = anonymous_input(resources, "enms-vault-key", password)

    client = directory / "vault-client"
    client.touch(mode=0o700)
    client.write_text(f'#!/bin/sh\nexec cat "{password_path}"\n', encoding="utf-8")

    encrypted = VaultLib().encrypt(
        dumps(values), secret=VaultSecret(password.encode("ascii")), vault_id=vault_id
    )
    variables = directory / "variables.vault"
    variables.touch(mode=0o600)
    variables.write_bytes(encrypted)
    return vault_id, client, variables


class AnsiblePlaybookService(Service):
    __tablename__ = "ansible_playbook_service"
    pretty_name = "Ansible Playbook"
    id = db.Column(Integer, ForeignKey("service.id"), primary_key=True)
    playbook_path = db.Column(db.SmallString)
    arguments = db.Column(db.SmallString)
    options = db.Column(db.Dict)
    pass_device_properties = db.Column(Boolean, default=False)
    credentials = db.Column(db.SmallString, default="device")
    named_credential_id = db.Column(Integer, ForeignKey("credential.id"))
    named_credential = relationship("Credential")

    exit_codes = {
        "0": "OK or no hosts matched",
        "1": "Error",
        "2": "One or more hosts failed",
        "3": "One or more hosts were unreachable",
        "4": "Parser error",
        "5": "Bad or incomplete options",
        "99": "User interrupted execution",
        "250": "Unexpected error",
    }

    __mapper_args__ = {"polymorphic_identity": "ansible_playbook_service"}

    def job(self, run, device=None):
        def fail(reason):
            return {"success": False, "result": reason}

        try:
            mode = getattr(run, "credentials", None) or "device"
            # Existing inventory-only jobs have no device from which to obtain credentials.
            inventory_job = not device and mode == "device" and not run.pass_device_properties
            if inventory_job:
                mode = "native"

            if mode not in ("device", "object", "native"):
                return fail("Unknown credential mode")

            if mode == "object" and not run.named_credential:
                return fail("Select a named credential")

            if not device and (
                mode == "device" or run.pass_device_properties
            ):
                return fail("Select Run Once per Device")

            root = Path(vs.playbook_path).resolve()
            playbook = (
                root / run.playbook_path.lstrip("/")
            ).resolve(strict=True)

            if (
                root not in playbook.parents
                or not playbook.is_file()
                or playbook.suffix not in (".yml", ".yaml")
            ):
                return fail("Invalid playbook path")

            arguments = split(run.sub(run.arguments or "", locals()))

            if not inventory_job and any(
                arg not in ("--check", "-C", "--diff", "-D")
                and not arg.startswith(("--tags=", "--skip-tags="))
                for arg in arguments
            ):
                return fail("Unsupported Ansible arguments")

            command = ["ansible-playbook", *arguments]
            extra_args = {}

            if device:
                command.extend(["-i", device.ip_address + ","])

            if run.pass_device_properties:
                extra_args.update(device.get_properties())

            if run.options:
                extra_args.update(run.sub(run.options, locals()))

            if any(
                str(k).lower().startswith("ansible_")
                for k in extra_args
            ):
                return fail("Ansible connection overrides are reserved")

            if (mode != "native" or extra_args) and not hasattr(os, "memfd_create"):
                return fail("Secure Ansible input requires Linux memory file support")

            with ExitStack() as inputs:
                if mode != "native":
                    auth = run.get_credentials(
                        device, add_secret=False, openssh_key=True
                    )

                    if not auth.get("username"):
                        return fail("SSH username required")

                    extra_args["ansible_user"] = auth["username"]
                    extra_args["ansible_connection"] = "ssh"
                    extra_args["ansible_ssh_args"] = (
                        "-o ControlMaster=no "
                        "-o ControlPath=none "
                        "-o StrictHostKeyChecking=yes"
                    )

                    if auth.get("openssh_key"):
                        material = auth.pop("openssh_key")

                        if isinstance(material, bytes):
                            material = material.decode("utf-8")

                        material = material.replace("\\r\\n", "\\n")
                        material = material.replace("\r\n", "\n")
                        material = material.strip() + "\n"

                        keyfile = anonymous_input(inputs, "enms-ssh-key", material)

                        validation = invoke(
                            [
                                "ssh-keygen", "-y", "-P", "",
                                "-f", str(keyfile)
                            ],
                            stdin=DEVNULL,
                            stdout=DEVNULL,
                            stderr=DEVNULL,
                            timeout=10,
                        )

                        if validation.returncode != 0:
                            return fail(
                                "SSH private key validation failed: "
                                "invalid format or passphrase required"
                            )
                        extra_args["ansible_ssh_private_key_file"] = str(keyfile)
                        extra_args["ansible_ssh_common_args"] = (
                            "-o IdentitiesOnly=yes -o IdentityAgent=none"
                        )

                    elif auth.get("password"):
                        extra_args["ansible_password"] = auth["password"]
                        extra_args["ansible_ssh_password_mechanism"] = (
                            "ssh_askpass"
                        )
                        extra_args["ansible_ssh_common_args"] = (
                            "-o PubkeyAuthentication=no"
                        )

                    else:
                        return fail("Missing SSH authentication material")

                if extra_args:
                    vault_id, client, variables = encrypted_extra_input(inputs, extra_args)
                    command.extend(["--vault-id", f"{vault_id}@{client}", "-e", "@" + str(variables)])

                command.append(str(playbook))

                run.log(
                    "info",
                    f"Executing Ansible playbook: {playbook.name}",
                    device,
                    logger="security",
                )

                result = invoke(
                    command,
                    cwd=str(root),
                    env=None if inventory_job else {
                        **environ, "ANSIBLE_STDOUT_CALLBACK": "ansible.posix.json"
                    },
                    stdin=DEVNULL,
                    stdout=PIPE,
                    stderr=PIPE,
                    text=True,
                    errors="replace",
                )

            if inventory_job:
                try:
                    callback = loads(result.stdout)
                except (ValueError, TypeError):
                    callback = None
                if not isinstance(callback, dict) or "plays" not in callback:
                    return {"success": result.returncode == 0, "exit_code": result.returncode,
                            "result": result.stdout if result.returncode == 0 else "Ansible execution failed"}
            return self.parse_ansible_output(
                run, device, result, playbook.name
            )

        except Exception as exc:
            return fail(
                "Ansible execution failed: " + type(exc).__name__
            )



    def parse_ansible_output(self, run, device, process, playbook):
        code = process.returncode

        def log(message):
            run.log("info", message, device)

        def classify_error(message):
            text = str(message).lower()
            categories = (
                ("could not resolve host", "DNS resolution failed"),
                ("unable to get local issuer", "Certificate issuer unavailable"),
                ("unable to verify the first certificate", "Certificate chain incomplete"),
                ("certificate has expired", "Certificate expired"),
                ("certificate verify failed", "Certificate verification failed"),
                ("certificate signature failure", "Certificate signature failure"),
                ("could not read certificate", "Invalid certificate format"),
                ("unable to load certificate", "Unable to load certificate"),
                ("could not read key", "Unable to load private key"),
                ("key values mismatch", "Certificate and private key mismatch"),
                ("certificate_key_mismatch", "Certificate and private key mismatch"),
                ("certificate_subject_mismatch", "Certificate subject mismatch"),
                ("certificate_rolled_back", "Deployment failed and rollback attempted"),
                ("certificate_too_old", "Replacement certificate expires too soon"),
                ("no such file or directory", "Required file or directory missing"),
                ("no such container", "Docker container missing"),
                ("no space left on device", "Insufficient disk space"),
                ("could not get lock", "Package manager lock unavailable"),
                ("failed to fetch", "Package repository unavailable"),
                ("curl: (6)", "Certificate download DNS failure"),
                ("curl: (7)", "Certificate download connection failed"),
                ("curl: (22)", "Certificate download HTTP error"),
                ("curl: (28)", "Certificate download timed out"),
                ("curl: (60)", "Certificate download TLS verification failed"),
                ("configuration file", "Nginx configuration error"),
                ("undefined variable", "Missing Ansible variable"),
                ("is undefined", "Missing Ansible variable"),
                ("could not find or access", "Source file unavailable"),

                ("host key verification failed", "SSH host verification failed"),
                ("permission denied", "Permission denied or SSH authentication failed"),
                ("connection refused", "Connection refused"),
                ("connection timed out", "Connection timed out"),
                ("no route to host", "No route to host"),
                ("could not resolve hostname", "DNS resolution failed"),
                ("missing sudo password", "Sudo password required"),
                ("a password is required", "Privilege escalation password required"),
                ("invalid callback", "Invalid Ansible callback"),
                ("syntax error", "Playbook syntax error"),
                ("no hosts matched", "No inventory hosts matched"),
                ("failed to connect", "SSH connection failed"),
                ("unreachable", "Target unreachable"),
            )
            for pattern, description in categories:
                if pattern in text:
                    return description
            return "Ansible execution failed"

        try:
            output = loads(process.stdout)
        except (ValueError, TypeError):
            reason = classify_error(process.stderr)
            log(f"Ansible returned invalid JSON. Exit code {code}. {reason}")
            return {
                "success": False,
                "exit_code": code,
                "result": reason,
                "error": "Missing or invalid JSON callback output",
            }

        stats = output.get("stats", {})
        tasks = []
        health = {}
        errors = []

        allowed_report_fields = {
            "hostname",
            "operating_system",
            "version",
            "kernel",
            "authenticated_user",
            "pending_updates",
            "reboot_required",
            "passwordless_sudo",
            "patch_mode",
            "running_kernel",
            "installed_kernels",
            "updates_before",
            "updates_after",
            "packages_before",
            "packages_after",
            "reboot_packages",
            "certificate_subject",
            "certificate_issuer",
            "certificate_expiration",
            "certificate_updated",
            "certificate_source",
            "certificate_mode",
            "nginx_version",
            "previous_nginx_version",
            "latest_nginx_version",
            "nginx_update_required",
            "service_status",

            # BUAgent maintenance
            "mode",
            "before",
            "target",
            "after",
            "openssl",
            "buagent",
            "vvagent",
            "backup",
            "outcome",
            "upgrade_required",
        }

        log(f"PLAYBOOK | {playbook}")
        log(f"HOSTS PROCESSED | {len(stats)}")
        log(f"EXIT CODE | {code}")

        totals = {
            "ok": 0,
            "changed": 0,
            "failed": 0,
            "unreachable": 0,
            "skipped": 0,
            "rescued": 0,
            "ignored": 0,
        }

        for play in output.get("plays", []):
            for task in play.get("tasks", []):
                name = task.get("task", {}).get("name", "Unnamed task")
                name = str(name).replace("\n", " ")[:160]

                for host, details in task.get("hosts", {}).items():
                    if details.get("unreachable"):
                        status = "UNREACHABLE"
                    elif details.get("failed"):
                        status = "FAILED"
                    elif details.get("skipped"):
                        status = "SKIPPED"
                    elif details.get("changed"):
                        status = "CHANGED"
                    else:
                        status = "OK"

                    if details.get("_ansible_no_log") or "censored" in details:
                        name = "Protected task"

                    entry = {
                        "task": name,
                        "status": status,
                    }

                    if status in ("FAILED", "UNREACHABLE"):
                        protected = (
                            details.get("_ansible_no_log")
                            or "censored" in details
                        )

                        if protected:
                            reason = "Protected task failed"
                        else:
                            diagnostic = " ".join(
                                str(details.get(field, ""))
                                for field in ("stderr", "stdout", "msg")
                            )
                            reason = classify_error(diagnostic)

                        if isinstance(details.get("rc"), int):
                            entry["return_code"] = details["rc"]
                            log(f"RETURN CODE | {details['rc']}")
                        entry["reason"] = reason
                        errors.append(reason)
                        log(f"{status} | {name} | {reason}")
                    else:
                        log(f"{status} | {name}")

                    tasks.append(entry)

                    message = details.get("msg")

                    if (
                        name in (
                            "Display health information",
                            "Display patch management information",
                            "eNMS Report",
                        )
                        and isinstance(message, dict)
                        and status in ("OK", "CHANGED")
                        and not details.get("_ansible_no_log")
                        and "censored" not in details
                    ):
                        log("========== MAINTENANCE REPORT ==========")

                        for key, value in message.items():
                            if key not in allowed_report_fields:
                                continue

                            label = key.replace("_", " ").upper()

                            if isinstance(value, (str, int, bool, float)):
                                clean = str(value).replace("\n", " ").replace("\r", " ")[:500]
                                health[key] = value
                                log(f"{label} | {clean}")

                            elif isinstance(value, list):
                                items = [
                                    str(item).replace("\n", " ").replace("\r", " ")[:200]
                                    for item in value[:1000]
                                    if isinstance(item, (str, int, bool, float))
                                ]
                                health[key] = items
                                log(f"{label} | {len(value)} entries")
                                for item in items[:50]:
                                    log(f"  - {item}")

                        log("========== END REPORT ==========")

        for values in stats.values():
            for key in totals:
                source_key = "failures" if key == "failed" else key
                totals[key] += int(values.get(source_key, 0))

        recap = " ".join(
            f"{key}={value}" for key, value in totals.items()
        )

        log(f"PLAY RECAP | {recap}")

        success = (
            code == 0
            and bool(stats)
            and bool(tasks)
            and totals["failed"] == 0
            and totals["unreachable"] == 0
        )

        if not stats and code == 0:
            summary = "No inventory hosts matched"
        elif not tasks and code == 0:
            summary = "No tasks executed"
        elif success:
            summary = "Playbook completed successfully"
        elif errors:
            summary = errors[0]
        else:
            summary = classify_error(process.stderr)

        log(summary)

        return {
            "success": success,
            "exit_code": code,
            "playbook": playbook,
            "result": health if health else summary,
            "summary": summary,
            "statistics": totals,
            "tasks": tasks,
            "errors": errors,
            "hosts_processed": len(stats),
            "reports_by_host": collect_reports(output),
        }


class AnsiblePlaybookForm(ServiceForm):
    form_type = HiddenField(default="ansible_playbook_service")
    playbook_path = SelectField("Playbook Path", choices=(), validate_choice=False)
    arguments = StringField(
        "Arguments (Ansible command line options)",
        substitution=True,
        help="ansible/arguments",
    )
    pass_device_properties = BooleanField(
        "Pass Device Inventory Properties (to be used "
        "in the playbook as {{name}} or {{ip_address}})"
    )
    credentials = SelectField(
        "Credentials",
        choices=(
            ("device", "Device Credentials"),
            ("object", "Named Credential"),
            ("native", "Ansible Native"),
        ),
    )
    named_credential = InstanceField(
        "Named Credential", model="credential"
    )
    options = DictField(
        "Options (passed to ansible as -e extra args)",
        substitution=True,
        help="ansible/options",
    )

    def validate(self, **kwargs):
        valid = super().validate(**kwargs)

        if self.credentials.data == "object" and not self.named_credential.data:
            self.named_credential.errors.append(
                "Select a named credential"
            )
            valid = False

        if self.run_method.data == "once" and self.pass_device_properties.data:
            self.credentials.errors.append(
                "Select Run Once per Device"
            )
            valid = False

        return valid
