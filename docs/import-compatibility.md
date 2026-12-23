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

Upload the original service/workflow archive in the application, or select the
required object types under Database Migration. The separate archive-upload
flow asks an administrator to confirm cross-version warnings when necessary.
Database Migration always separates Review from Apply.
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

## Database Migration: choose, review, then apply

Open **Admin → Database Migration** on a backed-up staging destination. Transfer
the native export directory through an approved channel and enter its folder name,
not a database filename or path.

- **Import portable automation** starts with Services and Workflow edges. New
  automation is owned by the importing administrator; source users and historical
  automation grants are not restored. The UI imports definitions only. Add
  execution dependencies from the export or provision them on the destination
  where the review allows an existing dependency.
- **Migrate a full environment** starts with Users, Groups, Credentials, Devices,
  Links, Networks, Pools, Services and Workflow edges. It preserves supported
  ownership, memberships and permissions without changing the destination admin.
  Select Scheduled tasks only if you need the definitions; they remain inactive.
- **Export data** has its own object selection and private-properties setting.
  Use a new folder name. Keep **Include private properties** off unless the
  recipient needs approved private values. Restrict access to exports and use an
  approved transfer channel.

Keep only types present in the export. A missing selected file can be addressed
by unselecting its type if nothing depends on it, or by re-exporting with the
missing data. Users and groups define membership and grants; devices provide
endpoints for links; networks depend on their member nodes and links; pools
carry saved target memberships; credentials can refer to groups or pools;
workflow edges need their workflow and both services; schedules need their
services and targets. Full environment review may require related objects in
the export instead of binding them to unrelated destination records. Transfer
and validate application files separately.

Choose **Definitions only** for normal migrations. It preserves definitions
without secret values so credentials can be provisioned through the destination
secrets process. Full environment **Restore supported private values** is for
trusted authorized exports that intentionally contain them. The destination must
already be able to read their encoding/encryption. If keys differ, reprovision
the values; never paste keys into the UI or logs. Restore Vault values separately.
Source user passwords are not restored, and incoming accounts cannot sign in
until their authentication provider and, for local accounts, a new credential
are provisioned.

Select **Review import** to validate the exact selection without writing database
changes. If the folder lacks files for selected object types, Review lists all
missing files together. Unselect those types only if you do not need them, or
choose an export that includes them. No selections change automatically.
Resolve any remaining conflicts or missing dependencies and review again. Select
**Apply** only after checking the report and confirming the backup. The review
expires and changes to its inputs require a fresh review. Import never clears
existing data or recomputes pool membership; use a separate empty staging
destination for replacement migrations and explicitly verify pool filters before
refreshing them.

### After applying

1. Provision credential values and Vault bindings through the approved process.
2. Verify accounts, authentication, MFA, administrator roles and permissions.
3. Check pool membership, execution targets and integrations with representative
   automation in staging.
4. Review schedules and enable only what should run.

## Full environment migration (administrators only)

**Portable automation import** remains the way to bring in services and
workflows without importing historical user identities or grants. Under
**Admin → Database Migration**, select **Migrate a full environment**, then
**Review import**, to review the environment's named data and relationships. The same native
export works across database engines; never feed an SQLite database file
directly to MariaDB.

1. Back up the destination database and application files. Prefer a separate
   non-demo staging instance for a first pass when many names overlap. Keep the
   native export private. Transfer its directory into the configured migration
   directory using your normal trusted administrative channel. Select only the
   models the export contains, including all referenced dependencies. Tasks
   omitted from the source are not created. Keep schedule execution paused during
   cutover and validate the application in staging.
2. Select **Definitions only** for exports without private fields. The review
   lists record counts, conflicts, renamed records, ownership and grants,
   original group policy and memberships, and new administrator accounts.
   Identity collisions are not assumed to be the same account or group. The
   destination admin and its existing group memberships and password are kept;
   ownership references to the source `admin` refer to that protected account.
3. A collision can be resolved by renaming an incoming record when offered.
   Nothing existing is overwritten. Check rewritten named relationships and
   review scripts, payloads, pool filters, and external mappings for old
   names, because free-form data is not rewritten. For non-renamable directory
   account conflicts, use a separate staging instance rather than creating
   duplicate identities. Do not treat identical names as a permission match.
4. Review the result and select **Apply full environment migration** only after
   backup and approval of the displayed access policy. The signed, expiring
   review is bound to the actor and migration plan. Apply rechecks inputs and
   conflicts and commits the database changes together. Imported jobs are
   inactive; initial pool memberships come from the archive, not a fresh
   evaluation against unrelated destination devices.
5. Imported accounts cannot sign in until an administrator edits the destination
   user and sets the authentication method. For a local user, also set a new
   password. Verify LDAP/TACACS identity mappings and authentication/MFA
   configuration before enabling directory users. Credential definitions are
   available immediately; provision omitted private values through your normal
   secrets process. An explicit **Restore supported private values** option
   accepts supported private-field encodings only when they can be read with
   destination configuration. It does not restore user password hashes, use a
   source key supplied in the browser, change the destination encryption key, or
   write secrets to Vault during the database transaction. If keys differ, use
   definitions-only plus secure reprovisioning. Review workflow execution
   credentials and targets before enabling a schedule.

File contents, Vault secrets, runtime history and external identity
configuration are not part of this transactional configuration import.
Migrate and validate application files separately. If an older export names
an unsupported permission or model, review the specific incompatibility rather
than silently dropping access rules.

### Diagnosing service name conflicts

eNMS 4.6 stores the exact full service name in a unique column. The scoped
label can repeat in separate workflows. Native migrations preserve both names,
and workflow links use the full name. A preflight distinguishes:

- **Exact duplicate in the export:** review each row and its listed parent
  workflow references. Name-only relationships cannot safely select between
  two identical full names. Re-export or correct the ambiguity at the source.
- **Source names compare equal only on the destination:** the database's
  actual name collation controls uniqueness. Keep one name and explicitly
  choose a distinct name for the other, or use a compatible staging database.
- **Existing destination object:** the report gives the stored destination
  name. No existing object is replaced. Review a distinct incoming name or
  run against a clean staging instance.

Source database IDs are displayed when present; native exports normally omit
them. The report always includes YAML row numbers. Older exports may have no
schema version or no metadata file; they still receive model and relationship
validation. A missing source version is reported as unknown, not inferred.

### Legacy group permission review

The shipped eNMS 4.6 and 4.6.5 static RBAC catalogs match. GET form grants
are also registered at runtime, so the review checks the running destination,
not just the JSON catalog. Matching entries are carried over without aliases
or wildcard grants. The report identifies the source group, row, field, and
each unavailable permission. If a required custom form or endpoint is
missing, install and review its equivalent destination integration before
re-running preflight. An unknown permission blocks apply.

The v4.6 distribution shipped stale `GET /settings_panel_form` and
`POST /rest/create_pool` entries in sample migrations despite not providing
corresponding handlers. For an identified 4.6 export, when absent from the
destination catalog these exact entries map to no grant and are listed in the
administrator's review. They are never redirected to a more powerful
endpoint. If the destination registers either exact entry, it is retained
normally. If the source used custom implementations of these entries, review
their equivalence before applying. No other missing entries are assumed to
be stale.

The Docker distribution registers the shipped **Configure BGP** model and its
`/configure_bgp_service_form` GET permission at startup without loading demo
records. A legacy grant for that exact form is preserved; it is not mapped
to a different permission. Registering the model and form does not run a job
or grant access to users without that permission. Unregistered third-party
forms still block preflight until their equivalents are installed and reviewed.

Incoming administrators listed in the review retain their source administrator
flag, but their authentication method is marked pending and source passwords
are never carried over. Password authentication and Flask-Login session
restoration both deny pending users. Provision the intended provider or a new
local credential explicitly before enabling them.

### Workflow relationship conflicts

Full-environment Review checks all exported workflow edges together, showing
the edge row, name and source ID (when present), the owning workflow, and both
endpoints. The original 4.6 exporter used exact names for these relationships
and omitted absent relationship values, not destination numeric
IDs. A missing owner in the export is not proof that the source database is
orphaned. Verify the edge in a read-only copy of the source and re-export the
owning workflow and all members when necessary.

A numeric reference can be resolved only to a uniquely identified service in
the same export. If a name and ID are both present they must agree. Scoped
labels and case-insensitive matches are diagnostic hints, never automatic
substitutions. The exact workflow owner and its direct members, including
nested workflows and the standard shared markers, define each edge. No
edges are skipped or recreated under inferred workflow names.


### Verified disconnected legacy workflow edges

An edge can be missing relationship fields in YAML for several reasons. Review
identifies such candidates automatically, but blocks them without matching backup
evidence. An infrastructure operator stages verification once; migration
administrators don't upload or paste JSON, or grant eNMS access to the backup.

1. On the trusted host holding the standalone source SQLite backup and immutable
   native YAML export, use the repository verifier with Python and PyYAML:

   ```sh
   install -d -m 0700 "$evidence_dir"
   python3 scripts/verify_workflow_orphans.py "$backup" "$exportdir/workflow_edge.yaml" --stage "$evidence_dir"
   ```

   Use a dedicated absolute evidence directory, not the export tree or an application
   files directory. Verify backup/export provenance first. This reads the inputs
   without modifying them and stages only the checksum and verified row identities.
   If the destination is another host, securely transfer **only the small generated
   evidence file** to the protected directory on that host. Never expose the source
   backup to the running app. Keep evidence files operator-writable only and readable
   by the app's runtime UID.

2. With Docker, set `ENMS_MIGRATION_EVIDENCE_HOST_DIR` to that protected absolute host
   directory and add `-f deploy/compose.migration-evidence.yml` after your existing
   Compose files. The overlay binds just the evidence directory read-only into the
   eNMS application. For a non-Docker installation, the default protected path is
   `/run/enms-migration-evidence`; the service operator can set
   `ENMS_MIGRATION_EVIDENCE_DIR` to another protected directory.
3. In **Database Migration**, select the export and click **Review full environment
   migration**. eNMS matches the evidence automatically against the exact edge YAML
   checksum. Review shows each proposed exclusion, its reason, retained edges, and
   totals. Partially connected edges and ambiguous or unverified records still block
   migration. If the report looks right, explicitly choose **Apply migration and
   exclude …**. It requires your signed review and records the exclusions in both
   the result and changelog. Nothing is deleted from either database or changed in
   the source files.

A matching checksum binds evidence to export content, not to a particular source
database by itself. Stage only verifier output generated against the authoritative
backup. If Review finds conflicts, don't hand-edit the evidence or original export.

### Migrating without schedules

Unselect **Tasks** to migrate without a task export. Review lists the
optional links from devices, pools and services (including workflows) to
the omitted schedules. Apply records those omissions in the changelog. No
placeholder task is created and no existing destination task is reused.
Pool filters, membership and permissions are still imported normally.

If **Tasks** is selected, include its original YAML with the selected
dependencies. Missing or inconsistent task relationships still block
Apply. Valid relationships are retained, and imported tasks stay inactive.
