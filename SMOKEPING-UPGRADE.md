# Ansible upgrade

New databases receive the optional credential reference at creation. For existing
installations inspect the ansible_playbook_service table before switching images.
If named_credential_id already exists, skip the schema change. Otherwise stop jobs,
back up the app database and files, verify the restore in staging, then apply the
following once with the application offline on SQLite or MariaDB.

    ALTER TABLE ansible_playbook_service ADD COLUMN named_credential_id INTEGER NULL REFERENCES credential(id);

For rollback restore the previous image, database and files together. Keep the
scheduler database backup paired with the app backup. Never switch database modes
as part of this update.

Keep the default app-files volume for existing volume installs. Set
ENMS_FILES_SOURCE to the existing absolute host files directory for a bind mount.
Verify the effective Compose configuration and contents before recreation.
A new empty bind mount hides existing content. Keep inventory, keys, private
playbooks, known_hosts and ansible.cfg outside the release image.

Test a named credential per device with host verification configured, then an
inventory-only job, a failed target and a scheduled report in staging. Preserve
the existing report selection. Do not run the old temporary pilot scripts on
an integrated image.

For a checkout already using the Smokeping layout, persist this in the
Compose environment before the first recreation and verify the resolved mount.

    ENMS_FILES_SOURCE=./eNMS/files

The nested eNMS/files directory is excluded from Git and Docker. The separate
top-level files directory contains upstream seed data and remains in the build.
