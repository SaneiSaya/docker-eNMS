"""Validated, data-only maintenance reports for the existing eNMS report surface."""

from datetime import datetime
from html import escape
from json import dumps
from math import isfinite
from re import DOTALL, compile, sub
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
            if kind == "health":
                outcome = "REVIEW"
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
    if report and status not in ("FAILED", "UNREACHABLE"):
        entries = report["metrics"] + [
            item for section in report["sections"] for item in section.get("items", [])
        ]
        levels = {entry["severity"] for entry in entries}
        if "failure" in levels:
            status = "FAILED"
        elif "warning" in levels and status in ("CURRENT", "SUCCESS", "CHANGED", "UPGRADED"):
            status = "WARNING"
    if status in ("CURRENT", "SUCCESS", "CHANGED", "UPGRADED") and (
        (supplied_exit is not None and exit_code is None) or
        record.get("hosts_processed") == 0 or stats.get("ignored") or
        stats.get("rescued") or ("ok" in stats and not stats["ok"]) or
        any(type(v) is not int or not 0 <= v <= 10**8
            for k, v in _mapping(record.get("statistics")).items() if k in (*STATS, "failures"))
    ):
        status = "REVIEW"
    tasks = []
    raw_tasks = record.get("tasks", [])
    if type(raw_tasks) is list:
        for task in raw_tasks[:MAX_TASKS]:
            if (type(task) is not dict or task.get("_ansible_no_log")
                    or "censored" in task or task.get("protected")
                    or task.get("task") == "Protected task"):
                continue
            if status != "UNREACHABLE" and task.get("status") in ("FAILED", "UNREACHABLE"):
                status = task["status"]
            name = _safe(task.get("task") or task.get("name"), 160)
            if name == "Validate named credential":
                tasks.append((name, _safe(task.get("status"), 32), ""))
            elif name and not SENSITIVE_LABEL.search(name):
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
    if status in {"FAILED", "UNREACHABLE", "NON-COMPLIANT"}:
        ink, fill = "#991b1b", "#fee2e2"
    elif status in {"REVIEW", "WARNING", "REBOOT REQUIRED"}:
        ink, fill = "#894008", "#fef3c7"
    elif status in {"PREVIEW", "SKIPPED", "INFO"}:
        ink, fill = "#334155", "#e2e8f0"
    else:
        ink, fill = "#065f46", "#d1fae5"
    return (f'<strong style="display:inline-block;font-size:12px;border-radius:12px;'
            f'padding:4px 10px;color:{ink};background:{fill}">{_e(status)}</strong>')


def _when(meta):
    stamp, duration = meta["runtime"], meta["duration"]
    try:
        stamp = datetime.fromisoformat(stamp).replace(microsecond=0).isoformat(sep=" ")
    except ValueError:
        pass
    try:
        hrs, mins, secs = duration.split(":")
        seconds = float(secs)
        if 0 <= seconds < 60 and 0 <= int(mins) < 60 and int(hrs) >= 0:
            duration = " ".join(f"{v:g}{u}" for v, u in (
                (int(hrs), "h"), (int(mins), "m"), (seconds, "s")) if v) or "0s"
    except (ValueError, OverflowError):
        pass
    return " · ".join(filter(None, [stamp, duration]))


def _cards(stats):
    cards = []
    for key in ("ok", "changed", "failed", "unreachable", "skipped", "ignored", "rescued"):
        if key not in stats or (key in ("skipped", "ignored", "rescued") and not stats[key]):
            continue
        label = "Successful" if key == "ok" else key.title()
        ink = "#145574"
        if stats[key]:
            ink = {"ok": "#047857", "failed": "#b91c1c", "unreachable": "#b91c1c",
                   "ignored": "#92400e", "rescued": "#92400e"}.get(key, ink)
        cards.append('<span style="display:inline-block;min-width:100px;margin:3px;'
                     'padding:10px 14px;background:#f0f6f9;border-radius:8px">'
                     f'<small>{label}</small><br><b style="font-size:22px;color:{ink}">'
                     f'{stats[key]}</b></span>')
    return "".join(cards)


def _fold(title, body):
    if not body:
        return ""
    return ('<details style="border-top:1px solid #dde6ee;padding:10px 0">'
            f'<summary style="cursor:pointer;color:#155e75;font-weight:bold">{_e(title)}</summary>'
            f'{body}</details>')


def _findings(report):
    if not report:
        return "<p>No valid structured status was supplied by the playbook.</p>"
    parts = []
    health = report["title"] == "Host health" and "schema_version" not in report
    metrics = report["metrics"]
    if health:
        parts.append("<h4>Host health</h4>")
        parts.append(_table(("Check", "Value", "Severity"), [
            (m["label"], m["value"], m["severity"]) for m in metrics[5:]]))
        parts.append("<h4>System information</h4>")
        parts.append(_table(("Property", "Value"), [
            (m["label"], m["value"]) for m in metrics[:5]]))
    else:
        parts.append(f'<h4>{_e(report["title"])}</h4>')
        if report["summary"]:
            parts.append(f'<p>{_e(report["summary"])}</p>')
        parts.append(_table(("Metric", "Value", "Severity"), [
            (m["label"], m["value"], m["severity"]) for m in metrics]))
    for section in report["sections"]:
        rows = section.get("rows") or [
            (item["label"], item["value"], item["severity"]) for item in section.get("items", [])
        ]
        if rows:
            parts.append(f'<h4>{_e(section["title"])}</h4>')
            parts.append(_table(section.get("columns", ("Item", "Value", "Severity")), rows))
    if report["recommendations"]:
        parts.append("<h4>Recommendations</h4><ul>" + "".join(
            f"<li>{_e(item)}</li>" for item in report["recommendations"]) + "</ul>")
    return "".join(parts)


def _detail(view, single):
    status, report, stats, tasks, meta = view
    parts = []
    if not single:
        title = " / ".join(filter(None, [meta["workflow_name"], meta["service_name"],
                                         meta["device_target"]]))
        parts.append(f'<h3>{_e(title)} {_badge(status)}</h3><p>{_e(_when(meta))}</p>')
    advice = {
        "UNREACHABLE": "Check the target address, SSH reachability and selected credential.",
        "FAILED": "Review the failed check or task before retrying.",
        "REBOOT REQUIRED": "Schedule a restart, then run the health check again.",
        "REVIEW": "Verify missing or inconclusive observations before accepting this result.",
    }.get(status)
    if advice:
        parts.append(f'<p><b>{advice}</b></p>')
    failures = [task for task in tasks if task[1] in ("FAILED", "UNREACHABLE")]
    parts.append(_table(("Task", "Status", "Reason"), failures))
    parts.extend([_cards(stats), _findings(report)])
    facts = [(k, v) for k, v in (("Exit code", meta["exit_code"]),
             ("Hosts processed", meta["reported_hosts"] or None),
             ("Mode", report.get("mode") if report else None)) if v is not None and v != ""]
    parts.append(_fold("Execution details", _table(("Field", "Value"), facts)))
    parts.append(_fold("Individual task results", _table(("Task", "Status", "Reason"), tasks)))
    # Only the same projected data visible above, never raw Ansible events or inventory.
    data = dict(status=status, statistics=stats, report=report)
    parts.append(_fold("Report JSON", '<pre style="white-space:pre-wrap">' +
                       _e(dumps(data, indent=2, ensure_ascii=False)) + '</pre>'))
    return ('<div style="background:white;border-radius:10px;padding:16px;margin:12px 0">'
            + "".join(parts) + "</div>")


def render_standard_report(kind, service_name, records, *, execution_success=None, result_link=""):
    views, batch_cards = [], []
    truncated = len(records) > MAX_RECORDS
    for row in records[:MAX_RECORDS]:
        by_host = _mapping(row.get("reports_by_host"))
        if not by_host:
            views.append(summarize_record(row, kind))
        elif len(by_host) == 1:
            host, data = next(iter(by_host.items()))
            views.append(summarize_record({**row, "device_target": row.get("device_target") or host,
                                           "result": data}, kind))
        else:
            batch = summarize_record(row, kind)
            batch_cards.append("<h4>Combined execution</h4>" + _cards(batch[2]) +
                               _fold("Batch tasks", _table(("Task", "Status", "Reason"), batch[3])))
            for host, data in by_host.items():
                if len(views) >= MAX_RECORDS:
                    truncated = True
                    break
                # A single callback recap cannot attribute a batch failure to each host.
                views.append(summarize_record({"result": data, "device_target": host,
                    "service_name": row.get("service_name"), "runtime": row.get("runtime"),
                    "success": True if row.get("success") is True else None}, kind))
        if len(views) > MAX_RECORDS:
            truncated = True
            break
    views = views[:MAX_RECORDS]
    statuses = {v[0] for v in views} or {"REVIEW"}
    if truncated:
        statuses.add("REVIEW")
    if execution_success is False:
        statuses.add("FAILED")
    for row in records[:MAX_RECORDS]:
        if len(_mapping(row.get("reports_by_host"))) > 1:
            status = summarize_record(row, kind)[0]
            if status in ("FAILED", "UNREACHABLE"):
                statuses.add(status)
    overall = next(s for s in WORST if s in statuses)
    single = len(views) == 1
    hosts = {v[4]["device_target"] for v in views if v[4]["device_target"]}
    subtitle = (f'Identified hosts: {len(hosts)} · {len(views)} records')
    if single:
        meta = views[0][4]
        subtitle = " · ".join(filter(None, [meta["device_target"], _when(meta)]))
    parts = ['<div style="font:15px/1.45 Arial,sans-serif;color:#18334c;background:#edf3f7;'
             'padding:14px;max-width:960px;margin:auto;overflow-wrap:anywhere">',
             '<div style="background:#102d46;color:white;padding:18px;border-radius:10px">',
             f'<small style="color:#a5e7df">{_e(TEMPLATES[kind])}</small>'
             f'<h2 style="margin:4px 0;color:white">{_e(_safe(service_name, 160))}</h2>'
             f'<div style="margin-bottom:12px">{_e(subtitle)}</div>{_badge(overall)}</div>']
    if not views:
        parts.append("<p>No execution records with reportable data were saved.</p>")
    if truncated:
        parts.append("<p>Some execution records were omitted. Review the full results.</p>")
    if kind == "workflow" or len(views) > 1:
        parts.append(_table(("Workflow outcome" if kind == "workflow" else "Outcome", "Records"),
                            [(s, sum(v[0] == s for v in views)) for s in WORST
                             if any(v[0] == s for v in views)]))
    for card in batch_cards:
        if sum(map(len, parts)) + len(card) > 120000:
            parts.append("<p>Additional batch tasks omitted. Review full results.</p>")
            break
        parts.append(card)
    for view in sorted(views, key=lambda row: WORST.index(row[0])):
        body = _detail(view, single)
        if sum(map(len, parts)) + len(body) > 240000:
            parts.append("<p>Additional details omitted. Review the full results.</p>")
            break
        parts.append(body)
    try:
        url = urlsplit(result_link)
        if url.scheme in {"http", "https"} and url.hostname and not url.username and not url.password:
            parts.append(f'<p><a href="{_e(result_link)}">Open eNMS results</a></p>')
    except ValueError:
        pass
    return "".join(parts) + "</div>"


def mail_report(html):
    """Flatten only built-in renderer markup and keep JSON in the interactive UI."""
    return sub(r"<details [^>]*>.*?</details>",
               lambda match: "" if ">Report JSON</summary>" in match[0] else
               sub(r"</?details[^>]*>", "", match[0]).replace(
                   "<summary ", "<div ").replace("</summary>", "</div>"),
               html, flags=DOTALL)


def result_page(rows):
    """Render saved built-in results using only the existing authorized result set."""
    records = [r for r in rows if isinstance(r, dict)]
    main = next((r for r in records if isinstance(r.get("properties"), dict)
                 and _safe(r["properties"].get("report")) in MARKERS), None)
    if main is None:
        return None
    props = main["properties"]
    kind = MARKERS[props["report"]]
    title = _safe(props.get("name"), 160) or TEMPLATES[kind]
    devices = [r for r in records if r.get("device_target")]
    body = render_standard_report(kind, title, devices or [main],
                                  execution_success=main.get("success"))
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<link rel="icon" type="image/png" href="/static/img/logo.png">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{_e(title)} · eNMS</title>'
            '<style>body{margin:0;background:#edf3f7}table{font-size:inherit}'
            'pre{overflow-wrap:anywhere}summary{padding:4px}details[open] summary{margin-bottom:8px}'
            '@media print{details{display:none}}</style></head><body>'
            f'<main>{body}</main></body></html>')
