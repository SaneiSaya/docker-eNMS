# Import compatibility for eNMS 4.6.x

The export format has its own `schema_version`. A release version is useful
context, not a compatibility decision. New exports use schema version 1;
older exports without that field are treated as legacy. Review the preflight
report before importing to a backed-up staging instance.

| Source | Policy |
| --- | --- |
| Other 4.6.x patch releases | Import the matching models and named relationships without editing the archive. Version differences alone do not reject it. |
| Older minor release or legacy export | Validate its payload and apply documented transformations, including the historical Boolean skip outcome and portable name-based references. |
| An older major release | Use explicit, documented migrations as required; this is not a promise of blanket major-version compatibility. |
| A newer application or schema version | Evaluate the actual models and fields, warn about the version, and refuse only unsupported or invalid content. |

For a workflow, export the containing workflow so its services, nested
workflows, and edges travel together. Restore separately named inventory, credentials, and other actual execution dependencies first.
New services, nested workflows and imported tasks are owned by the importing user.
Historical owners and grants are not applied, and automation imports do not
create users or groups. The report records original creators for audit and
distinguishes historical permissions groups from missing execution dependencies.
The Alerts panel and server security/changelog logs record final outcomes.
If the report offers to open a missing group's setup form, it prefills the
original name only. Compare its permissions with the source installation's
group configuration before saving; service archives do not carry the original
group definition. Per-object permissions present in the archive are shown as
review evidence, not as the global group policy or new grants. No group or
membership is created by the importer. Missing
or inaccessible dependencies, unsupported fields, or name conflicts are
reported without committing anything. If a conflict exists, rename one
copy at the source or validate in a fresh staging instance. This import
does not delete or replace existing records. Built-in workflow markers are
reused unchanged. Imported tasks are inactive and are not sent to the
scheduler. A workflow import does not run its embedded code.

Upload the original service/workflow archive in the application or select
the required YAML models in the database migration form. An administrator
reviews a version/schema warning and explicitly confirms when necessary.
The importer validates every submitted copy again before opening the write
phase. For the administrator REST migration endpoint, `preflight_only: true`
returns the compatibility report without importing; `confirm_compatibility:
true` acknowledges the warning on an import request. Reports identify
applied transformations and the first blocking conflict, missing dependency,
or unsupported field; correct it and rerun validation.

Use only an authorized export source. The loader accepts normal YAML types
and legacy tuples, not Python objects or executable YAML tags. Service
archives are read as bounded data and are never extracted onto the server.
If a private field uses a different Fernet key, the importer stops and
reports the field without printing its value. Validate the original key in
a dedicated staging instance or deliberately re-export without private fields
and configure those credentials separately. Do not paste keys into a log.

Regression inputs use the original bundled 4.5 migration snapshots, with
inert source and namespaced objects for CI. Run these compatibility checks for maintenance pull requests, protected branch pushes,
and 4.6.x version tags. Carry the same independent schema, preflight report,
transaction, and fixture principles forward to the separate future automation
platform without assuming its schemas are interchangeable.

Track additional verified sources
as fixtures rather than assuming every plugin or release is compatible.
