"""Validated, data-only maintenance reports for the existing eNMS report surface."""

from html import escape
from math import isfinite
from re import compile
from urllib.parse import urlsplit

TEMPLATES = {
    "maintenance": "Standard Maintenance Report",
    "health": "Standard Health Check Report",
    "compliance": "Standard Compliance Report",
    "workflow": "Standard Workflow Report",
}
TEMPLATE_PREFIX = "eNMS builtin report v1: "
MARKERS = {TEMPLATE_PREFIX + key: key for key in TEMPLATES}
LEGACY_NAMES = {"Display health information", "Display patch management information", "eNMS Report"}
LEGACY_FIELDS = {
    "hostname", "operating_system", "version", "kernel", "authenticated_user",
    "pending_updates", "reboot_required", "passwordless_sudo", "patch_mode",
    "running_kernel", "installed_kernels", "updates_before", "updates_after",
    "packages_before", "packages_after", "reboot_packages", "certificate_subject",
    "certificate_issuer", "certificate_expiration", "certificate_updated",
    "certificate_source", "certificate_mode", "nginx_version", "previous_nginx_version",
    "latest_nginx_version", "nginx_update_required", "service_status",
    "mode", "before", "target", "after", "openssl", "buagent", "vvagent",
    "backup", "outcome", "upgrade_required",
}
STATS = ("ok", "changed", "failed", "skipped", "unreachable", "ignored", "rescued")
STATUSES = {
    "SUCCESS", "CURRENT", "UPGRADED", "CHANGED", "PREVIEW", "REVIEW",
    "WARNING", "FAILED", "UNREACHABLE", "SKIPPED", "REBOOT REQUIRED", "NON-COMPLIANT",
}
SEVERITIES = {"info", "success", "warning", "failure"}
WORST = ("UNREACHABLE", "FAILED", "NON-COMPLIANT", "REBOOT REQUIRED", "WARNING",
         "REVIEW", "PREVIEW", "SKIPPED", "UPGRADED", "CHANGED", "CURRENT", "SUCCESS")
SENSITIVE_LABEL = compile(
    r"(?i)\b(?:passwords?|passphrases?|secrets?|tokens?|credentials?|"
    r"private[ _-]*keys?|api[ _-]*keys?|authorization)\b"
)
SENSITIVE_VALUE = compile(
    r"(?i)-----BEGIN [^-\r\n]*PRIVATE KEY-----|\b(?:bearer|basic)\s+[\w+/=.-]{8,}"
    r"|(?:password|passphrase|secret|token|api[_-]?key|private[_-]?key)\s*[:=]"
    r"|://[^/\s@]+:[^/\s@]+@"
)
MAX_TEXT = 512
MAX_REPORT_TEXT = 32768
MAX_RECORDS = 80
MAX_TASKS = 40


class InvalidReport(ValueError):
    pass


def _text(value, limit=MAX_TEXT):
    if type(value) is not str or len(value) > limit:
        raise InvalidReport("Invalid text field")
    if SENSITIVE_VALUE.search(value):
        raise InvalidReport("Sensitive value")
    return value


def _label(value):
    value = _text(value, 100)
    if not value.strip() or SENSITIVE_LABEL.search(value):
        raise InvalidReport("Invalid or sensitive label")
    return value


def _scalar(value):
    if value is None or type(value) is bool:
        return value
    if type(value) is int and abs(value) <= 10**16:
        return value
    if type(value) is float and isfinite(value) and abs(value) <= 10**16:
        return value
    return _text(value)


def _list(value, size):
    if type(value) is not list or len(value) > size:
        raise InvalidReport("Invalid item list")
    return value


def _object(value, fields):
    if type(value) is not dict or value.keys() - fields:
        raise InvalidReport("Unknown or invalid fields")
    return value


def _entry(entry):
    entry = _object(entry, {"label", "value", "severity"})
    severity = _text(entry.get("severity", "info"), 12)
    if severity not in SEVERITIES or "value" not in entry:
        raise InvalidReport("Invalid labeled value")
    return {"label": _label(entry.get("label")), "value": _scalar(entry["value"]),
            "severity": severity}


def _section(section):
    section = _object(section, {"title", "type", "items", "columns", "rows"})
    title = _label(section.get("title"))
    kind = section.get("type")
    if kind == "key_value" and not ({"columns", "rows"} & section.keys()):
        return {"title": title, "type": kind,
                "items": [_entry(item) for item in _list(section.get("items"), 24)]}
    if kind != "table" or "items" in section:
        raise InvalidReport("Invalid section type")
    columns = [_label(value) for value in _list(section.get("columns"), 8)]
    rows = []
    for row in _list(section.get("rows"), 40):
        cells = [_scalar(value) for value in _list(row, 8)]
        if len(cells) != len(columns) or (
            len(cells) > 1 and type(cells[0]) is str and SENSITIVE_LABEL.search(cells[0])
        ):
            raise InvalidReport("Invalid or sensitive table row")
        rows.append(cells)
    if not columns:
        raise InvalidReport("Table has no columns")
    return {"title": title, "type": kind, "columns": columns, "rows": rows}


def validate_report(value):
    """Return a fixed-depth copy. No raw task output or arbitrary keys are retained."""
    value = _object(value, {"schema_version", "title", "status", "summary", "mode",
                            "metrics", "sections", "recommendations"})
    if type(value.get("schema_version")) is not int or value["schema_version"] != 1:
        raise InvalidReport("Unsupported schema version")
    status = _text(value.get("status"), 32).strip().upper()
    if status not in STATUSES:
        raise InvalidReport("Unknown report status")
    result = {
        "schema_version": 1, "title": _label(value.get("title")), "status": status,
        "summary": _text(value.get("summary", "")),
        "mode": _text(value.get("mode", ""), 32),
        "metrics": [_entry(item) for item in _list(value.get("metrics", []), 20)],
        "sections": [_section(item) for item in _list(value.get("sections", []), 12)],
        "recommendations": [_text(item) for item in _list(value.get("recommendations", []), 12)],
    }
    if len(repr(result)) > MAX_REPORT_TEXT:
        raise InvalidReport("Report exceeds display budget")
    return result


def _legacy_value(value, depth=0):
    if type(value) is list and depth < 2:
        return [_legacy_value(item, depth + 1) for item in _list(value, 80)]
    if type(value) is dict and depth < 2 and len(value) <= 40:
        return {_label(key): _legacy_value(item, depth + 1) for key, item in value.items()}
    return _scalar(value)


def report_payload(task_name, details):
    """Filter a report task; call this on each host's JSON event before storing it."""
    if (type(details) is not dict or task_name not in LEGACY_NAMES
            or details.get("_ansible_no_log") or "censored" in details
            or details.get("skipped") or details.get("failed") or details.get("unreachable")):
        return {}
    msg = details.get("msg")
    if type(msg) is not dict or "censored" in msg or msg.get("_ansible_no_log"):
        return {}
    result = {}
    if task_name == "eNMS Report" and "report" in msg:
        try:
            result["report"] = validate_report(msg["report"])
        except InvalidReport:
            result["report_invalid"] = True
    for field in LEGACY_FIELDS.intersection(msg):
        try:
            result[field] = _legacy_value(msg[field])
        except InvalidReport:
            continue
    return result


def collect_reports(output):
    """Extract allowlisted report tasks from the existing Ansible JSON callback."""
    result = {}
    for play in _sequence(_mapping(output).get("plays")):
        for task in _sequence(_mapping(play).get("tasks")):
            task = _mapping(task)
            name = _mapping(task.get("task")).get("name")
            if type(name) is not str or name not in LEGACY_NAMES:
                continue
            for host, event in _mapping(task.get("hosts")).items():
                public_host = _safe(host, 160)
                if not public_host or len(result) >= MAX_RECORDS and public_host not in result:
                    continue
                data = report_payload(name, event)
                if data:
                    previous = result.setdefault(public_host, {})
                    if data.get("report_invalid") and "report" in previous:
                        previous.pop("report")
                    if "report" in data:
                        previous.pop("report_invalid", None)
                    previous.update(data)
    return result


def _sequence(value):
    return value if type(value) is list else ()


def _safe(value, limit=MAX_TEXT):
    try:
        return _text(value, limit)
    except InvalidReport:
        return ""


def _count(value):
    return value if type(value) is int and 0 <= value <= 10**8 else 0


def _mapping(value):
    return value if type(value) is dict else {}


def callback_fields(output):
    """Overlay public callback fields without touching the service's native result."""
    reports = collect_reports(output)
    stats = _mapping(_mapping(output).get("stats"))
    if not stats and not reports:
        return {}
    totals = {key: sum(_count(_mapping(host).get(
        "failures" if key == "failed" else key)) for host in stats.values())
        for key in STATS}
    return {"reports_by_host": reports, "statistics": totals, "hosts_processed": len(stats)}


def health_summary(data):
    fields = (("hostname", "Hostname"), ("operating_system", "Operating system"),
              ("version", "Version"), ("kernel", "Kernel"),
              ("authenticated_user", "SSH account"), ("pending_updates", "Pending updates"),
              ("reboot_required", "Reboot required"), ("passwordless_sudo", "Passwordless sudo"))
    if not {"pending_updates", "reboot_required", "passwordless_sudo"}.intersection(data):
        return None
    metrics, issues, missing = [], [], False
    for key, label in fields:
        value = data.get(key)
        severity = "info"
        if key == "pending_updates":
            valid = type(value) is int and 0 <= value <= 10**8
            if valid:
                severity = "warning" if value else "success"
                if value:
                    issues.append("Updates pending")
        elif key in ("reboot_required", "passwordless_sudo"):
            valid = type(value) is bool
            if valid:
                problem = value == (key == "reboot_required")
                severity = "warning" if problem else "success"
                if problem:
                    issues.append("Reboot required" if value else "Passwordless sudo unavailable")
                value = "Yes" if value else "No"
        else:
            value = _safe(value)
            valid = bool(value.strip())
        if not valid:
            missing = True
            value, severity = "Unknown", "warning"
        metrics.append({"label": label, "value": value, "severity": severity})
    status = "REBOOT REQUIRED" if data.get("reboot_required") is True else (
        "WARNING" if issues else "REVIEW" if missing else "SUCCESS")
    if missing:
        issues.append("Incomplete observations")
    return dict(title="Host health", status=status, mode="", metrics=metrics,
                summary=" · ".join(issues) or "No issues reported by these checks.",
                sections=[], recommendations=[])


def summarize_record(record, kind=None):
    """Project only safe report data and explicitly selected execution metadata."""
    data = _mapping(record.get("result"))
    stats = _mapping(record.get("statistics"))
    stats = {
        key: _count(stats.get(key, stats.get("failures") if key == "failed" else None))
        for key in STATS if key in stats or key == "failed" and "failures" in stats
    }
    report = None
    if "report" in data:
        try:
            report = validate_report(data["report"])
        except InvalidReport:
            pass
    if report is None and "report" not in data and not data.get("report_invalid"):
        if kind == "health":
            report = health_summary(data)
        metrics = []
        for key in sorted(LEGACY_FIELDS.intersection(data)):
            try:
                metrics.append({"label": key.replace("_", " ").title(),
                                "value": _scalar(data[key]), "severity": "info"})
            except InvalidReport:
                pass
        if metrics and report is None:
            outcome = _safe(data.get("outcome"), 30).upper()
            report = {"title": "Legacy playbook report",
                      "status": outcome if outcome in STATUSES else "REVIEW",
                      "mode": _safe(data.get("mode") or data.get("patch_mode")
                                    or data.get("certificate_mode"), 32),
                      "summary": "", "metrics": metrics, "sections": [], "recommendations": []}
    supplied_exit = record.get("exit_code")
    exit_code = supplied_exit if type(supplied_exit) is int else None
    if stats.get("unreachable") or exit_code == 3:
        status = "UNREACHABLE"
    elif record.get("success") is False or stats.get("failed") or exit_code not in (0, None):
        status = "FAILED"
    else:
        status = report["status"] if report and record.get("success") is True else "REVIEW"
    tasks = []
    raw_tasks = record.get("tasks", [])
    if type(raw_tasks) is list:
        for task in raw_tasks[:MAX_TASKS]:
            if (type(task) is not dict or task.get("_ansible_no_log")
                    or "censored" in task or task.get("protected")
                    or task.get("task") == "Protected task"):
                continue
            name = _safe(task.get("task") or task.get("name"), 160)
            if name and not SENSITIVE_LABEL.search(name):
                tasks.append((name, _safe(task.get("status"), 32),
                              _safe(task.get("reason"), 160)))
    meta = {key: _safe(record.get(key), 160) for key in
            ("service_name", "workflow_name", "device_target", "runtime", "duration")}
    return status, report, stats, tasks, {
        **meta, "exit_code": exit_code, "reported_hosts": _count(record.get("hosts_processed")),
    }


def _e(value):
    return escape("" if value is None else str(value), quote=True)


def _table(columns, rows):
    if not rows:
        return ""
    heading = "".join(f'<th scope="col" style="text-align:left;padding:8px">{_e(x)}</th>' for x in columns)
    output = [f'<table style="width:100%;border-collapse:collapse"><thead><tr>{heading}</tr></thead><tbody>']
    for index, row in enumerate(rows):
        background = "#f1f5f9" if index % 2 == 0 else "#ffffff"
        cells = ""
        for column, value in zip(columns, row):
            content = _e(value)
            if column == "Severity" and value in SEVERITIES:
                content = _badge({"info": "INFO", "success": "PASS", "warning": "WARNING",
                                  "failure": "FAILED"}[value])
            cells += f'<td style="padding:8px;overflow-wrap:anywhere">{content}</td>'
        output.append(f'<tr style="background:{background}">{cells}</tr>')
    return "".join(output) + "</tbody></table>"


def _badge(status):
    color = ("#dc2626" if status in {"FAILED", "UNREACHABLE", "NON-COMPLIANT"}
             else "#d97706" if status in {"REVIEW", "WARNING", "REBOOT REQUIRED"}
             else "#64748b" if status in {"PREVIEW", "SKIPPED", "INFO"}
             else "#15803d")
    return f'<strong style="color:{color}">{_e(status)}</strong>'


def render_standard_report(kind, service_name, records, *, execution_success=None, result_link=""):
    """Render trusted inline HTML usable in both the UI and mail. No second eval."""
    views = []
    for row in records[:MAX_RECORDS]:
        by_host = _mapping(row.get("reports_by_host"))
        if len(views) >= MAX_RECORDS:
            break
        if len(by_host) <= 1:
            if by_host:
                host, data = next(iter(by_host.items()))
                row = {**row, "device_target": row.get("device_target") or host, "result": data}
            views.append(row)
            continue
        first = True
        for host, data in list(by_host.items())[:MAX_RECORDS - len(views)]:
            views.append({**row, "device_target": host, "result": data,
                          "statistics": row.get("statistics") if first else {},
                          "tasks": row.get("tasks") if first else []})
            first = False
        if len(views) >= MAX_RECORDS:
            break
    projected = [summarize_record(row, kind) for row in views]
    statuses = {item[0] for item in projected} or {"REVIEW"}
    if execution_success is False:
        statuses.add("FAILED")
    overall = next(status for status in WORST if status in statuses)
    heading = escape(_safe(service_name, 160))
    result = ['<div style="font:15px Arial,sans-serif;color:#10243e;background:#f1f5f9;'
              'padding:16px;max-width:960px;margin:auto;overflow-wrap:anywhere">',
              f'<div style="background:#10243e;color:white;padding:18px;border-radius:10px">'
              f'<small style="color:#94e3dc">{_e(TEMPLATES[kind])}</small>'
              f'<h2 style="margin:6px 0;color:white">{heading}</h2></div><p>{_badge(overall)}</p>' ]
    hosts = {item[4]["device_target"] for item in projected if item[4]["device_target"]}
    result.append(f"<p>Execution records shown: {len(projected)} · Identified hosts: {len(hosts)}</p>")
    try:
        url = urlsplit(result_link)
        if url.scheme in {"http", "https"} and url.hostname and not url.username and not url.password:
            result.append(f'<p><a href="{_e(result_link)}">Open eNMS results</a></p>')
    except ValueError:
        pass
    if kind == "workflow":
        summary = {status: sum(row[0] == status for row in projected) for status in WORST}
        result.append(_table(("Workflow outcome", "Records"), [(k, v) for k, v in summary.items() if v]))
    if not projected:
        result.append("<p>No execution records with reportable data were saved.</p>")
    if len(records) > MAX_RECORDS:
        result.append("<p>Some execution records were omitted from this report.</p>")
    for status, report, stats, tasks, meta in projected:
        result.append('<div style="background:#fff;margin:12px 0;padding:12px">')
        title = " / ".join(meta[k] for k in ("workflow_name", "service_name", "device_target") if meta[k])
        result.append(f"<h4>{_e(title or 'Execution record')} · {_badge(status)}</h4>")
        facts = [(label, meta[key]) for key, label in (
            ("runtime", "Timestamp"), ("duration", "Duration"), ("exit_code", "Exit code"),
            ("reported_hosts", "Hosts processed"))
            if meta[key] not in ("", None) and (key != "reported_hosts" or meta[key])]
        if report and report["mode"]:
            facts.append(("Mode", report["mode"]))
        result.append('<p style="color:#475569">' + " &nbsp; · &nbsp; ".join(
            f"{_e(k)}: {_e(v)}" for k, v in facts) + "</p>")
        task_totals = "".join(
            f'<span style="display:inline-block;padding:9px 12px;margin:3px;'
            f'background:#e9f2f6;border-radius:6px">{key.title()} '
            f'<b style="font-size:17px">{stats[key]}</b></span>'
            for key in STATS if key in stats)
        if kind != "compliance":
            result.append(task_totals)
        if report:
            result.append(f'<h4>{_e(report["title"])}</h4><p>{_e(report["summary"])}</p>')
            result.append(_table(("Metric", "Value", "Severity"),
                [(item["label"], item["value"], item["severity"]) for item in report["metrics"]]))
            for section in report["sections"]:
                rows = section.get("rows") or [
                    (item["label"], item["value"], item["severity"]) for item in section.get("items", [])
                ]
                if rows:
                    result.append(f'<h4>{_e(section["title"])}</h4>')
                    result.append(_table(section.get("columns", ("Item", "Value", "Severity")), rows))
            if report["recommendations"]:
                result.append("<h4>Recommendations</h4><ul>" + "".join(
                    f"<li>{_e(item)}</li>" for item in report["recommendations"]) + "</ul>")
        else:
            result.append("<p>No valid structured status was supplied by the playbook.</p>")
        if kind == "compliance":
            result.append(task_totals)
        if kind == "health":
            tasks = [task for task in tasks if task[1].upper() not in ("OK", "SUCCESS")]
        result.append(_table(("Task", "Status", "Reason"), tasks))
        result.append("</div>")
        if sum(map(len, result)) > 240_000:
            result.append("<p>Remaining detail was omitted to keep the report within its size limit.</p>")
            break
    return "".join(result) + "</div>"
