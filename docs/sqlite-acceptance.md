# SQLite application database and acceptance migration

The application and scheduler have independent databases. A standard install
defaults to MariaDB 10.11 for the application. For a **new** installation,
`./install.sh --app-db sqlite` uses SQLite for the application and keeps the
scheduler's separate MySQL service and data volume unchanged. The installer
records the application choice in the protected `.env` and refuses to switch
an existing installation. SQLite mode requires Compose 2.24.4 or later and
stores the database, journal, and sidecars in the named `app-sqlite` volume
mounted at `/var/lib/enms/sqlite`. Rebuild or recreate the application
without deleting volumes to preserve this data. Use a single application
instance with the local SQLite volume, not multiple writers on shared storage.

With manual Compose, use `-f docker-compose.yml -f deploy/compose.sqlite.yml`
on every SQLite app operation. Do not assume changing a flag copies or
converts database records. The application-only and separate scheduler
deployment configurations remain independent.

## Existing acceptance VM: MariaDB to fresh SQLite target

This procedure changes **only the acceptance app**. It creates a fresh SQLite
destination and deliberately leaves the old MariaDB database, its volume,
the original `.env`, the scheduler database and its jobs in place. It
copies the acceptance app's local administrator password protection into the
fresh SQLite baseline, using the existing encryption key. It does **not**
copy other MariaDB records or demo data. The next step is to review and import
the native SQLite-origin migration export into that blank baseline. Do not run
these commands against production; do not run `docker compose down`, remove
volumes, regenerate `.env`, or select orphan removal.

1. Verify you are on the disposable acceptance VM and in the existing Compose
   project. Have verified backups of the acceptance databases and protected
   `.env`, plus your existing native migration export. Keep all those files
   private. The one-time admin bridge supports a local database administrator,
   the same `FERNET_KEY`, and no Vault-backed admin. If it refuses to run,
   stop rather than changing the old password or deleting data.
2. From the approved candidate checkout, run the following in Bash. If this
   installation does not use an NGINX Docker network, omit the final
   reverse-proxy overlay from both arrays. For the existing network, keep it
   last so it adds the proxy attachment without reconnecting the scheduler.

```bash
set -euo pipefail
export COMPOSE_PROFILES=
base=(docker compose -f docker-compose.yml -f deploy/compose.reverse-proxy.yml)
acc=(docker compose -f docker-compose.yml -f deploy/compose.sqlite.yml
     -f deploy/compose.sqlite-acceptance.yml -f deploy/compose.reverse-proxy.yml)

"${base[@]}" ps
"${acc[@]}" config --quiet
ENMS_SOURCE_REVISION="$(git rev-parse HEAD)" "${acc[@]}" build enms

# Private pipe. Do not add tee, tracing, a tty, or an output file.
"${base[@]}" exec -T enms python - export < build/docker/sqlite-admin-transfer.py |
  "${acc[@]}" run --rm --no-deps -T enms python /eNMS/build/docker/sqlite-admin-transfer.py seed

"${acc[@]}" up -d --no-deps --wait enms
"${acc[@]}" ps enms
```

The one-time seed refuses to overwrite an existing SQLite file. After a
successful seed, skip that command on later rebuilds and use the same overlay
list. If the pipeline fails, **do not run the next command**. The running
MariaDB-backed app has not yet switched. Inspect the failure without
displaying password material, and do not clear the SQLite volume as a routine
retry. The normal installer refuses to recreate an app running with acceptance
isolation enabled.

3. Sign in with the **existing destination admin password** and verify the
   same trusted HTTPS endpoint. The app is detached from the existing scheduler
   and rejects scheduled callbacks in acceptance mode. This protects against
   old job IDs referring to different SQLite rows. Some scheduling controls
   are unavailable; imported tasks still remain inactive. Do not re-enable
   scheduling against the old job store for a different application database.
4. Select only the models in your native export and run **Review full
   environment migration** with **Definitions only**. Leave **Include private
   properties** off, and leave Tasks unselected if the export omitted them.
   Validate object counts, original names, ownership, permissions, workflow
   links and credential definitions before applying. SQLite's name comparison
   and MariaDB's collation differ; keep cross-database compatibility in a
   separate test. The backup SQLite file is a recovery artifact; do not replace
   the acceptance SQLite file with the production database.

### Rollback

If you need to return to the original MariaDB-backed acceptance app, reuse
the `base` array above and run:

```bash
"${base[@]}" up -d --no-deps --wait enms
```

This reconnects the app to the original database and scheduler configuration
without recreating either database or deleting the SQLite volume. It is
appropriate only if the original scheduler jobs were approved for that
MariaDB-backed acceptance app. Check login, scheduler policy and the TLS
proxy. For later SQLite backups, use SQLite's online backup mechanism or stop
the acceptance application before copying its database; do not copy only a
busy database file and ignore its journal or WAL.
