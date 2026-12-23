"""Unit coverage without initializing the application's database and scheduler."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest import TestCase, main

path = Path(__file__).resolve().parents[2] / "eNMS/standard_reports.py"
spec = spec_from_file_location("standard_reports", path)
reports = module_from_spec(spec)
spec.loader.exec_module(reports)


def document(**overrides):
    return dict(schema_version=1, title="Maintenance", status="CURRENT", **overrides)


def record(data=None, **overrides):
    return {"result": data or {}, "success": True, "device_target": "fixture",
            "statistics": {"ok": 5, "changed": 0, "skipped": 2}, **overrides}


class ReportTests(TestCase):
    def test_linux_callback_to_selected_template(self):
        import json
        host = dict(hostname="lab", operating_system="Ubuntu", version="24.04",
                    kernel="6.8", authenticated_user="operator", pending_updates=0,
                    reboot_required=True, passwordless_sudo=True)
        callback = {"plays": [{"tasks": [{"task": {"name": "Display health information"},
                    "hosts": {"lab": {"msg": host}}}]}], "stats": {"lab": {"ok": 7, "failures": 0}}}
        fields = reports.callback_fields(json.loads(json.dumps(callback)))
        for kind in reports.TEMPLATES:
            html = reports.render_standard_report(kind, "Linux - Health Check", [record(**fields)])
            self.assertIn("operator", html)
            self.assertIn(">7<", html)
            if kind == "health":
                self.assertIn("REBOOT REQUIRED", html)
                self.assertIn("Host health", html)
        host.update(reboot_required=False)
        self.assertEqual(reports.summarize_record(record(host), "health")[0], "SUCCESS")
        host.update(passwordless_sudo=False)
        self.assertEqual(reports.summarize_record(record(host), "health")[0], "WARNING")
        host.update(passwordless_sudo=True, pending_updates="0")
        self.assertEqual(reports.summarize_record(record(host), "health")[0], "REVIEW")

    def test_no_hosts_and_missing_fields(self):
        self.assertEqual(reports.callback_fields({}), {})
        partial = record({"pending_updates": 0})
        self.assertEqual(reports.summarize_record(partial, "health")[0], "REVIEW")
        self.assertIn("Unknown", reports.render_standard_report("health", "Test", [partial]))

    def test_failed_callback_overrides_health(self):
        fields = reports.callback_fields({"stats": {"host": {"failures": 1}}})
        self.assertEqual(reports.summarize_record(record(**fields), "health")[0], "FAILED")

    def test_single_host_layout_and_mail(self):
        host = dict(hostname="lab", operating_system="Ubuntu", version="24.04",
                    kernel="6.8", authenticated_user="operator", pending_updates=0,
                    reboot_required=True, passwordless_sudo=True)
        row = record(host, service_name="Linux - Health Check", runtime="2026-12-23 01:00:55.415378",
                     duration="0:00:21", exit_code=0, tasks=[dict(task="Inspect", status="OK")])
        html = reports.render_standard_report("health", row["service_name"], [row])
        self.assertEqual(html.count(row["service_name"]), 1)
        for text in ("21s", "Host health", "System information", "Individual task results",
                     "Execution details", "Report JSON", "Schedule a restart"):
            self.assertIn(text, html)
        self.assertNotIn(".415378", html)
        email = reports.mail_report(html)
        for text in ("<details", "<summary", "Report JSON", "<pre"):
            self.assertNotIn(text, email)
        for text in ("REBOOT REQUIRED", "Inspect", "Exit code", "operator"):
            self.assertIn(text, email)

    def test_mixed_devices_and_protected_failures(self):
        rows = [record({"report": document()}, device_target="good"),
                record(success=False, device_target="offline", statistics={"unreachable": 1},
                       tasks=[dict(task="sensitive", protected=True, reason="never-render")])]
        html = reports.render_standard_report("health", "Weekly", rows)
        self.assertLess(html.index("offline"), html.index("good"))
        self.assertIn("SSH reachability", html)
        self.assertNotIn("never-render", html)
        self.assertIn("Identified hosts: 2", html)

    def test_no_false_green_for_ignored_or_conflicting_results(self):
        for stats in ({"ok": 0}, {"failed": "1"}, {"ignored": 1}, {"rescued": 1}):
            self.assertEqual(reports.summarize_record(
                record({"report": document()}, statistics=stats))[0], "REVIEW")
        bad = document(metrics=[dict(label="Check", value="bad", severity="failure")])
        self.assertEqual(reports.summarize_record(record({"report": bad}))[0], "FAILED")

    def test_dynamic_data_cannot_inject_markup_into_mail(self):
        row = record({"report": document(summary="</details><script>bad</script>")})
        html = reports.mail_report(reports.render_standard_report("maintenance", "Lab", [row]))
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_result_page_projects_devices_without_service_internals(self):
        main = {"properties": {"name": "Health <lab>", "report": reports.TEMPLATE_PREFIX + "health",
                               "named_credential_id": 3}, "success": True, "payload": "PRIVATE"}
        row = record({"reboot_required": True}, tasks=[
            {"task": "Validate named credential", "status": "OK", "reason": "PRIVATE"},
            {"task": "Protected task", "status": "OK"}])
        for rows in ([row, main], [main, row]):
            page = reports.result_page(rows)
            self.assertIn('<link rel="icon" type="image/png" href="/static/img/logo.png">', page)
            for value in ("<!doctype html>", "REBOOT REQUIRED", "Health &lt;lab&gt;",
                          "Validate named credential", "Individual task results"):
                self.assertIn(value, page)
            for value in ("named_credential_id", "PRIVATE", "Protected task", "Open eNMS results"):
                self.assertNotIn(value, page)
        self.assertIsNone(reports.result_page([row]))
        self.assertIsNone(reports.result_page([{"properties": {"report": "custom"}}]))

    def test_new_yaml_fields_need_no_python_allowlist_change(self):
        sample = document(metrics=[{"label": "Queue Drain Time", "value": 19.3}])
        result = reports.report_payload("eNMS Report", {"msg": {"report": sample}})
        output = reports.render_standard_report("maintenance", "Agent service", [record(result)])
        self.assertIn("Queue Drain Time", output)
        self.assertIn("19.3", output)
        self.assertIn("CURRENT", output)
        self.assertIn(">5<", output)
        self.assertIn(">0<", output)
        self.assertIn("Skipped", output)

    def test_legacy_names_and_flat_fields_survive(self):
        for name in reports.LEGACY_NAMES:
            data = reports.report_payload(name, {"msg": {
                "pending_updates": 3, "before": "9.40", "after": "9.42", "outcome": "CURRENT",
            }})
            self.assertEqual(data["pending_updates"], 3)
            self.assertEqual(data["after"], "9.42")
            self.assertIn("9.42", reports.render_standard_report("maintenance", "Agent", [record(data)]))

    def test_missing_and_bad_schema_is_not_green(self):
        bad = reports.report_payload("eNMS Report", {"msg": {"report": {"schema_version": 7}}})
        self.assertTrue(bad["report_invalid"])
        for data in ({}, bad):
            html = reports.render_standard_report("health", "Service", [record(data)])
            self.assertIn("REVIEW", html)
            self.assertIn("No valid structured status", html)

    def test_failure_and_unreachable_take_precedence(self):
        data = {"report": document()}
        self.assertEqual(reports.summarize_record(record(data, success=False))[0], "FAILED")
        self.assertEqual(reports.summarize_record(record(data, statistics={"unreachable": 1}))[0], "UNREACHABLE")
        self.assertEqual(reports.summarize_record(record(data, exit_code=2))[0], "FAILED")

    def test_preview_and_workflow_rollup(self):
        preview = document(mode="preview")
        preview["status"] = "PREVIEW"
        rows = [record({"report": preview}, device_target="one", service_name="Agent"),
                record({"report": document()}, device_target="two", service_name="Patching")]
        html = reports.render_standard_report("workflow", "Weekly", rows)
        for part in ("Workflow outcome", "PREVIEW", "Identified hosts: 2", "Agent", "Patching"):
            self.assertIn(part, html)

    def test_no_log_censored_and_failed_tasks_are_never_reported(self):
        payload = {"report": document()}
        for flag in ({"_ansible_no_log": True}, {"censored": ""}, {"failed": True}, {"skipped": True}):
            self.assertEqual(reports.report_payload("eNMS Report", {"msg": payload, **flag}), {})
        self.assertEqual(reports.report_payload("Unrelated task", {"msg": payload}), {})

    def test_json_callback_collection_keeps_hosts_separate(self):
        different = document(mode="preview")
        different["status"] = "PREVIEW"
        callback = {"plays": [{"tasks": [{"task": {"name": "eNMS Report"}, "hosts": {
            "host-one": {"msg": {"report": document()}},
            "host-two": {"msg": {"report": different}},
            "host-private": {"msg": {"report": document()}, "_ansible_no_log": True},
        }}]}]}
        result = reports.collect_reports(callback)
        self.assertEqual({key: val["report"]["status"] for key, val in result.items()},
                         {"host-one": "CURRENT", "host-two": "PREVIEW"})
        html = reports.render_standard_report("workflow", "Demo", [record(reports_by_host=result)])
        self.assertIn("host-one", html)
        self.assertIn("host-two", html)
        self.assertNotIn("host-private", html)

    def test_secrets_and_unapproved_shape_rejected(self):
        for item in ({"label": "API Key", "value": "sample"}, {"label": "Value", "value": "token=sample"},
                     {"label": "Bogus", "value": {"nested": "no"}}, {"label": "Bogus", "value": "a" * 513}):
            with self.assertRaises(reports.InvalidReport):
                reports.validate_report(document(metrics=[item]))

    def test_browser_and_email_render_share_html_escaping(self):
        html = reports.render_standard_report(
            "compliance", "<Report & example>", [record({"report": document(summary="<sample> {{ literal }}")})],
            result_link="https://enms.example.invalid/result?a=1&b=2",
        )
        self.assertIn("&lt;Report &amp; example&gt;", html)
        self.assertIn("&lt;sample&gt; {{ literal }}", html)
        self.assertIn("a=1&amp;b=2", html)
        self.assertNotIn("<script", html)
        self.assertNotIn("stylesheet", html)


if __name__ == "__main__":
    main()
