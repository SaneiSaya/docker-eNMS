# Install eNMS 4.6.5 with Docker Compose

## Recommended: install from the GitHub Container Registry (GHCR)

The [verified 4.6.5 registry release](https://github.com/SaneiSaya/docker-eNMS/releases/tag/v4.6.5-r2) supports fresh Linux/amd64 installations and [in-place upgrades from stock r1 deployments](upgrade-r2.md). It includes the exact digest-pinned application and scheduler images, Compose files and installer, so you do not need Git, a source build, or a registry login.

### Prerequisites

- Linux x86-64 with Docker Engine running, Docker Compose v2.24.4 or newer and permission to run Docker.
- Python 3, `flock`, `curl`, `tar`, `sha256sum` and at least 5 GiB of free disk; allow additional space for runtime data and backups.
- Outbound HTTPS access to GitHub, GHCR and the supporting image registries.

### Upgrading from r1

Verify the three downloads below and extract r2 in a separate directory. Stop before the fresh install command. From the new directory, run `python3 upgrade-r1.py /absolute/path/to/r1` for a read-only check. Follow [the backup, apply and rollback instructions](upgrade-r2.md) before proceeding.

### Fresh install

On a trusted Linux host, download the versioned archive, manifest and checksums from the release:

```bash
(
set -euo pipefail
mkdir -p enms-download
cd enms-download
release=https://github.com/SaneiSaya/docker-eNMS/releases/download/v4.6.5-r2
curl -fLO "$release/enms-4.6.5-2fee571f8568-52784053753-1.tar.gz"
curl -fLO "$release/enms-release.json"
curl -fLO "$release/SHA256SUMS"
sha256sum -c SHA256SUMS
tar -xzf enms-4.6.5-2fee571f8568-52784053753-1.tar.gz
cd enms-4.6.5-2fee571f8568-52784053753-1
./install.sh --registry
)
```

Run the extraction and installer only if checksum verification succeeds. The installer validates the digest-pinned image references, platform and source revision, creates a protected `.env` with unique secrets for a new project, pulls the prebuilt images and waits for startup without building the application or scheduler. It prints the local URL. Sign in as `admin` using the initial password privately stored in the owner-only `.env` (mode 600). Never share that file or its values.

The default registry installation has **four services**: eNMS with persistent SQLite application data, a separate scheduler, persistent MySQL scheduler database and Redis. No MariaDB container is started. If you prefer MariaDB for a new application database, choose this at the initial install instead:

```bash
./install.sh --registry --app-db mariadb
```

This starts the additional MariaDB service. The scheduler still uses its separate MySQL database. Do not switch an existing database backend by changing the flag.

### Manage a registry installation

Run Compose from the extracted release directory; keep the generated `.env`, project name, and persistent volumes together. For SQLite, include all three files:

```bash
docker compose -f docker-compose.yml -f deploy/compose.sqlite.yml -f deploy/compose.registry.yml ps
docker compose -f docker-compose.yml -f deploy/compose.sqlite.yml -f deploy/compose.registry.yml logs --tail=100 enms
```

For the MariaDB option, omit `-f deploy/compose.sqlite.yml`. Use the same file set for routine Compose operations. Re-running `./install.sh --registry` verifies the same release and reuses existing state; do not use `--build`, change digest references, or run `down --volumes`. For a running r1 installation, extract r2 separately and follow the [upgrade and rollback guide](upgrade-r2.md). Preserve the original directory, `.env` and volumes. Custom overlays and split deployments require a separate migration plan. The advanced source-checkout options below are not files included in the fresh-install registry bundle.

The exact source revision and immutable app/scheduler digests are recorded in `enms-release.json`. Both fresh database modes were tested using the published images, and anonymous downloads were independently verified. Linux/amd64 is the tested platform.

## Alternative: build from a source checkout

Use a trusted Linux host with Git, Docker Engine, the Compose v2 plugin,
OpenSSL and network access to package and image repositories. The application
and scheduler are built from the checked-out repository; no eNMS archive or
prebuilt eNMS image is required. Docker still pulls base images and database
services. New installs use empty volumes; take separate backups before
migrating any existing deployment.

## Automated source installation

From the Git checkout, run `./install.sh`. It checks Docker and Compose,
generates unique secrets into a new owner-only `.env` if this project has
no existing state, builds the two images from the selected source revision,
and waits for the complete stack. If `.env` already exists, it is reused
unchanged. Restore the original file if an existing project has lost it.
Keep the protected `.env` and volume backups together; never copy secret
values into a ticket or a shared log. The installer reports the URL and
where to read the initial admin password privately. It requires Git,
Python 3, `flock`, Compose v2 with `--wait-timeout`, and 5 GiB free disk.
This section applies to the source build only. The verified registry release is described above.

MariaDB is the default for **source builds**. For a new SQLite-based deployment,
run `./install.sh --app-db sqlite`; the scheduler still uses separate MySQL.
For switching a current acceptance app without losing its admin password or
deleting MariaDB, follow [the SQLite acceptance runbook](sqlite-acceptance.md).

## Optional demo data (source checkout)

A standard installation initializes with **no demonstration inventory**.
On a separate training VM or isolated Compose project, run:

```sh
./install.sh --demo
```

After the stack is healthy, the installer imports the original upstream
demo devices, links, networks, services, workflows, workflow edges, pools,
and tasks with the existing migration engine. All imported tasks stay
inactive and no demo job is sent to the scheduler. Demo services and
workflows are disabled until an operator reviews them and explicitly enables
them. The original fixture files are retained. Imported credential records
do not receive their sample secrets. The original administrator row and its
demo group memberships are not imported. New demonstration users are
non-admin local accounts with independent, undisclosed random passwords;
an administrator can reset them if needed. The generated administrator
password, Fernet key, session key, and any existing scheduler jobs are not
changed. Review every destination, script and credential before enabling
demo services; never run them from a production-connected deployment.

For an existing **training** installation running images that include the
demo importer, schedule a maintenance window and take verified backups of
both databases and persistent volumes first. Then, from the same checkout
and Compose project, run (use an isolated training stack with Vault disabled):

```sh
docker compose exec -T enms python -m flask --app eNMS.server:server demo-import --existing
```

The command refuses collisions instead of overwriting existing records.
It reuses the existing built-in shared workflow services where required.
A second import into the same successfully imported installation is a
no-op. If you see a collision or a marker/database mismatch, don't remove
the marker to force an import; use a fresh training project or restore the
matching database and volume backups.

## Complete source installation (manual Compose)

1. Clone https://github.com/SaneiSaya/docker-eNMS and check out the intended
   tested commit or release tag. During development, use the branch under review.
2. Copy `.env.example` to `.env`, set mode `600` and fill every secret.
   Use separate values from `openssl rand -hex 32` for the database
   credentials, Redis password, initial admin password, Flask secret and
   scheduler token. Use `openssl rand -base64 32 | tr '+/' '-_'` for
   `FERNET_KEY`; keep the trailing padding. Use hex for DB passwords
   because the Compose configuration embeds them in SQLAlchemy URLs.
   Keep `.env` out of version control, container images, shared logs and
   unencrypted backups.
3. Optionally record the build revision, then start the complete stack:

   ```sh
   export ENMS_SOURCE_REVISION="$(git rev-parse HEAD)"
   docker compose up -d --build
   docker compose ps
   ```

   On supported Compose releases, add `--wait` to wait for readiness. The
   stack creates its own networks and volumes. No NGINX, existing Docker
   networks, separate database install or Vault instance is needed.
4. Browse to http://127.0.0.1:5000 on the host. From another machine,
   use an SSH tunnel (`ssh -L 5000:127.0.0.1:5000 user@host`) or an approved
   TLS proxy. If you change the bind port, tunnel to that port; the app's
   container still listens on port 5000. Bootstrap user `admin` starts with `ENMS_ADMIN_PASSWORD` on
   **new** app databases. Changing that variable does not reset an existing
   user's password. The scheduler defaults to those same REST credentials.
   If you rotate the bootstrap password or use a dedicated authorized API
   account, update `ENMS_USER` / `ENMS_PASSWORD` as appropriate and recreate
   the scheduler to pick up the change. Use the narrowest account permissions
   that permit the intended scheduled tasks.

There are five containers in the standard installation: the eNMS app,
MariaDB, the independent scheduler, MySQL and Redis. The databases and Redis
have no published ports. Scheduler APIs are private to the Compose project,
and app requests to those APIs require the shared token. Vault is off by
default. The app starts against a clean database with its built-in baseline
configuration, not the demo data.

## Split deployments (source checkout)

Use separate hosts or separate project names (`docker compose -p NAME`).
Keep the same `SCHEDULER_API_TOKEN` on both sides. Compose interpolates the
whole standard configuration when you select individual services. In
application-only mode, satisfy unused scheduler database variables with fresh
random values, not other systems’ credentials. The standalone scheduler file
only needs its two DB passwords, the shared token, and remote app URL and
credentials. When using that file by itself, pass the project root’s
`--env-file .env` explicitly as shown below.

- **Application and remote scheduler.** Set `SCHEDULER_ADDR` to the
  standalone scheduler's protected HTTPS URL and run
  `docker compose -f docker-compose.yml -f deploy/compose.application-only.yml up -d --build enms`. Compose starts only the app, MariaDB
  and Redis. The remote scheduler's `ENMS_ADDR` must point back to the
  protected app URL. To trust a private scheduler CA, set
  `SCHEDULER_CA_BUNDLE` to the container path of that CA file.
- **Standalone scheduler and remote application.** Set `ENMS_ADDR` to the
  app's protected HTTPS URL. Set `ENMS_USER` and `ENMS_PASSWORD` for its REST
  API, and leave `VERIFY_CERTIFICATE=1`. Run
  `docker compose --env-file .env -f deploy/compose.scheduler.yml -f deploy/compose.remote-scheduler.yml up -d --build`.
  Only MySQL and the scheduler start. Without the loopback overlay, no port
  is published. The overlay binds only to loopback; route traffic through a
  dedicated HTTPS reverse proxy
  and restrict its source to the remote application. Do not publish port
  8000 on all host interfaces. Forward the
  `X-eNMS-Scheduler-Token` header to the upstream without logging it.

Both directions are distinct: eNMS authenticates scheduling operations
with the shared token, and the scheduler authenticates task callbacks with
eNMS REST credentials. Keep the scheduler a single instance per job
database; an APScheduler 3 SQL job store is not a distributed worker lock.

## Optional NGINX and Vault (source checkout)

### Host-based NGINX

For host-based NGINX, point the application upstream at
`http://127.0.0.1:5000`. Terminate TLS there, forward the original Host
and trusted `X-Forwarded-Proto`, and preserve WebSocket upgrades if you
use those features. The default configuration does not expose the legacy
per-session terminal ports; keep them behind an authenticated, restricted
proxy if you need that optional deployment. Set `SERVER_URL` to the externally used HTTPS URL.
Set `FORWARDED_ALLOW_IPS` only to the actual trusted proxy source address
as seen from the container, not a wildcard. The app is also usable directly
on the host without NGINX.

### NGINX in another Docker project on the same host

Use [Docker Compose external networking](https://docs.docker.com/compose/how-tos/networking/#use-an-existing-network) so Compose reattaches eNMS when it recreates the container. A one-off `docker network connect` is not part of the service definition. This overlay attaches only the application to the existing proxy network; MariaDB, MySQL, Redis, and the scheduler keep their original networks and ports. The standard install does not require NGINX or an external network.

Set `SERVER_URL` in `.env` to the externally reachable HTTPS base URL without a trailing slash. Include the application prefix if applicable. The proxy overlay removes host port publishing. Container health checks still use internal port 5000. After deployment generate a fresh report and verify its results link.

1. Verify NGINX and eNMS are on the same Docker host and that `docker network inspect nginx_proxy` succeeds. If the operator uses a different existing network, set `ENMS_PROXY_NETWORK` in the eNMS `.env`. Declare the same network as external in the NGINX Compose project and attach the NGINX service to it there as well.
2. Keep your existing checkout path, Compose project name, and `.env`. Run the following from the eNMS checkout, using the same `-p` argument if you originally set it explicitly:

   ```sh
   docker compose -f docker-compose.yml -f deploy/compose.reverse-proxy.yml config --quiet
   docker compose -f docker-compose.yml -f deploy/compose.reverse-proxy.yml up -d --no-deps --wait enms
   ```

   Use **both files** on every command that can recreate eNMS, including future `up --build` upgrades. The standard `./install.sh` currently uses only the base file; for a proxy-connected install, use the two-file Compose commands instead. Do not run `down -v`; this change does not require rebuilding the image, recreating the databases, or deleting volumes.
3. Configure the containerized NGINX upstream as `http://enms:5000`, not a container IP. If multiple eNMS deployments share the network, set a unique `ENMS_PROXY_ALIAS` per project and use that alias for its upstream. Validate NGINX with `nginx -t` and reload it if an existing upstream still points at an old container address after recreation. Verify the external HTTPS URL returns the expected responses for GET and HEAD.

Keep the external network limited to trusted proxy and app services. If using forwarded headers, set `FORWARDED_ALLOW_IPS` to the trusted proxy source address as seen by eNMS, not a wildcard. Keep TLS at NGINX and use the loopback binding only for standalone or host-proxy deployments.

### Vault

For an existing Vault, set `ENMS_VAULT_ENABLED=1`, a trusted HTTPS
`VAULT_ADDR` and the application-scoped `VAULT_TOKEN`; initialize policy and
credential storage before enabling it. For a single-host lab Vault, use
`docker compose -f docker-compose.yml -f deploy/compose.vault.yml up -d vault`,
initialize and unseal it with `docker compose` using the same two files,
then enable eNMS with a scoped token and restart the app using those files.
The sample Vault uses a persistent named volume, is not in dev mode, and
does not publish a port. It uses HTTP on an isolated Docker bridge and is
not a substitute for a properly secured TLS Vault cluster. Never store
unseal keys or a root token in the app's `.env`. Back up Vault storage and
retain unseal recovery material separately. For optional services on fresh
hosts, consult your organization's trust, backup and scan requirements.

## Persistent state and upgrades

- **SQLite or MariaDB** holds application state; **MySQL** holds the scheduler job
  store. Back up the application database and scheduler database separately. For SQLite, use a consistent SQLite backup rather than copying a live database file. `docker compose down` keeps
  volumes; `docker compose down -v` destroys project volumes. Do not use
  `-v` for routine shutdowns or rebuilds.
- Named volumes also keep application setup JSON, files (including
  playbooks), device configuration history, projects, logs, and Redis data.
  Use a protected configuration-copy or restore procedure for administrator
  changes. Do not bind-mount source over `/eNMS` or scheduler code.
- Keep the Fernet and Flask secret keys stable when rebuilding or restoring.
  Database init environment variables only apply to a new DB volume;
  rotate existing database credentials through the database itself.
- This standard layout does not copy legacy bind-mounted host paths or
  migrate jobs automatically. An existing SQLite job store remains a
  separate source to back up and migrate deliberately. Do not point a
  new service at an untrusted serialized job database. Disable the old
  scheduler before enabling the replacement to avoid duplicate callbacks.
- The app/scheduler image CI report does not cover supporting databases,
  Redis, Vault, reverse proxies or your host. Scan your exact deployed
  images as part of deployment review.
