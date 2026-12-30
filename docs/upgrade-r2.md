# Upgrade a registry installation from v4.6.5-r1 to r2

Use this procedure for a healthy standard Linux/amd64 registry project with
SQLite or MariaDB and the bundled scheduler. Custom Compose files, bind mounts,
source builds, split deployments and database changes are outside this procedure.

Download the r2 archive, enms-release.json and SHA256SUMS from the same GitHub
release into an empty directory. Run `sha256sum -c SHA256SUMS` before extraction.
Extract into a separate directory. Keep both directories. From the new bundle run

    python3 upgrade-r1.py /absolute/path/to/r1

This read-only check requires the original project directory, protected .env,
running healthy application and scheduler and locally available rollback images.
Use the same Docker context and account as the original installation.

Schedule downtime. Pause scheduled work, drain jobs and keep clients disconnected
until acceptance. Take and verify a consistent backup of the project including
.env, both databases and all named volumes using your normal backup system.
Restart the original stack if stopped for backup. Never use down --volumes.
Run the following from the separate r2 directory after preflight passes.

    python3 upgrade-r1.py /absolute/path/to/r1 --apply

The script pulls and verifies both images before replacing the registry overlay,
manifest and README in the original directory. It recreates only the application
and scheduler. Keep managing the deployment from that original directory.
Protect .before-r2 as it contains credentials and release metadata. It does
not contain your database backups. Confirm login, saved services and schedules
before resuming tasks.

On startup failure the script attempts to restore the previous images. To undo
a completed upgrade while the stack is healthy, run

    python3 upgrade-r1.py /absolute/path/to/r1 --rollback --apply

Rollback reuses the current data. If automatic recovery fails, keep clients
offline, restore deploy/compose.registry.yml, enms-release.json and README.txt
from .before-r2 in the original directory and run ./install.sh --registry there.
For corrupted state, restore the matching database and volume snapshots before
restarting. Never generate replacement secrets.
