# Standard reports

In Step 4 of a service, select **Standard Maintenance Report**,
**Standard Health Check Report**, **Standard Compliance Report**, or
**Standard Workflow Report**. This selects the built-in renderer and HTML
format. The existing display and email switches still control delivery.
Keep the built-in marker in the Report field. Existing custom report bodies
and Jinja2 settings are unaffected.

A built-in report reads saved execution records for the current service path,
or the current workflow subtree. It displays execution outcome separately
from the playbook's operational status. Failed and unreachable executions
override positive playbook output. Missing or invalid structured data gets a
review status (or the actual failure), with available execution metadata.
Ansible's OK count already includes changed tasks; the report displays each
statistic separately. Retain device results if successful device detail is
important; “Save only failed results” suppresses those records.

## Playbook contract, version 1

Use a task named **eNMS Report** with an `ansible.builtin.debug` mapping at
`msg.report`. The current schema:

| Field | Contract |
| --- | --- |
| `schema_version` | Required integer, exactly `1`. |
| `title` | Required public display title, up to 100 characters. |
| `status` | Required: SUCCESS, CURRENT, UPGRADED, CHANGED, PREVIEW, REVIEW, WARNING, FAILED, UNREACHABLE, SKIPPED, REBOOT REQUIRED, NON-COMPLIANT. |
| `summary` | Optional text, up to 512 characters. |
| `mode` | Optional text, up to 32 characters. |
| `metrics` | Up to 20 entries with `label`, `value`, and optional `severity`. |
| `sections` | Up to 12 `key_value` sections (up to 24 `items` in metric format) or `table` sections (up to 8 `columns` and 40 `rows` of equal width). |
| `recommendations` | Up to 12 strings, 512 characters each. |

A section also needs a `title`. Values may be text, booleans, finite numbers,
or null. Severity is `info`, `success`, `warning`, or `failure`. New metric
labels, columns and values require no eNMS source edits once the upgraded
build is installed. The examples under `docs/examples/standard-reports/`
show two reporting-only playbooks without production hosts or changes.

The renderer never evaluates data as Jinja2, Python, or HTML. Only send fields
intended for the recipients. Known sensitive labels and common secret
patterns are rejected, but this cannot identify every secret: never pass
whole command outputs, credential variables, private keys, or raw task
payloads. Keep `no_log: true` on sensitive Ansible tasks. Existing
report authorization and email settings still apply.

## Upgrade and rollback checklist

Validate an image pinned to the reviewed commit in a disposable Compose
project with synthetic inventory and its own database, volumes, and mail
sink. Rehearse the examples using the normal Ansible service wizard and
built-in templates, then add a metric in YAML only and rerun it. Check
Results, workflow rollup, and email, plus one existing custom report.
Verify named credentials, SSH host verification, the scheduler, and local
files separately before replacing any live image.

Before an approved rollout, record the current image digest and effective
Compose configuration and back up the persistent database and files.
Roll back to the verified previous digest and the same mounts and overrides,
then check application health and reopen an existing report. This feature
adds no database columns or migration; do not restore or replace live data
just to roll back the code. Services saved with built-in report markers need
their previous report settings restored if running a build predating them.
