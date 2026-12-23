#!/usr/bin/env bash
# Start eNMS from a source checkout or a digest-pinned registry release. Never source the Compose .env as shell code.
set -euo pipefail

usage() {
  printf '%s\n' 'Usage: ./install.sh [--registry] [--app-db mariadb|sqlite] [--demo]' \
    'Build from a Git checkout, or pull digest-pinned images from a release bundle.' \
    '--registry: install from enms-release.json without building images.' \
    'Default: clean production initialization, without demo data.' \
    '--app-db: select the database for a new install (source default MariaDB, registry default SQLite).' \
    '--demo: explicitly import bundled training data after the stack is healthy.'
}
fail() { printf 'eNMS installer: %s\n' "$*" >&2; exit 1; }

demo=false
registry=false
requested_backend=""
while (( $# )); do
  case "$1" in
    --demo) demo=true; shift ;;
    --registry) registry=true; shift ;;
    --app-db)
      [[ -z $requested_backend && ${2-} =~ ^(mariadb|sqlite)$ ]] ||
        fail '--app-db requires mariadb or sqlite and may be specified only once.'
      requested_backend=$2; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; fail 'unknown argument.' ;;
  esac
done

for utility in docker python3 flock df awk grep dirname; do
  command -v "$utility" >/dev/null || fail "$utility is required."
done
$registry || command -v git >/dev/null || fail 'git is required for source installation.'
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
cd -- "$root"
[[ -r docker-compose.yml && -r .env.example && -r setup/settings.json ]] ||
  fail 'run install.sh from a complete eNMS checkout or release bundle.'
# Lock this checkout without writing a lock file or modifying permissions.
exec 9<"$root"
flock --nonblock 9 || fail 'another installer is running in this checkout.'
umask 077

# Do not let exported shell values silently override credential values in .env.
unset ENMS_DB_ROOT_PASSWORD ENMS_DB_PASSWORD SCHEDULER_DB_ROOT_PASSWORD SCHEDULER_DB_PASSWORD
unset ENMS_REDIS_PASSWORD ENMS_ADMIN_PASSWORD ENMS_SECRET_KEY FERNET_KEY SCHEDULER_API_TOKEN
unset ENMS_PASSWORD ENMS_APP_DB_BACKEND ENMS_SQLITE_ACCEPTANCE
unset ENMS_REGISTRY_APP_IMAGE ENMS_REGISTRY_SCHEDULER_IMAGE
export COMPOSE_PROFILES=

# Use the standard Compose file, not an external COMPOSE_FILE or local override.
compose=(docker compose --project-directory "$root" --env-file "$root/.env" -f "$root/docker-compose.yml")
docker compose version >/dev/null 2>&1 || fail 'Docker Compose v2 is required.'
compose_help=$(docker compose up --help) || fail 'could not inspect Docker Compose options.'
grep -q -- '--wait-timeout' <<<"$compose_help" ||
  fail 'upgrade Docker Compose v2 to a version supporting up --wait-timeout.'
docker_root=$(docker info --format '{{.DockerRootDir}}' 2>/dev/null) ||
  fail 'Docker Engine is unavailable. Start it or check Docker permissions.'
space_path=$root
if [[ -n $docker_root && -d $docker_root && -x $docker_root ]]; then
  space_path=$docker_root
elif [[ -n $docker_root ]]; then
  printf '%s\n' 'Could not check the Docker daemon filesystem; checking the checkout filesystem instead.' >&2
fi
available=$(df -Pk -- "$space_path" | awk 'NR == 2 {print $4}')
[[ $available =~ ^[0-9]+$ && $available -ge 5242880 ]] ||
  fail 'at least 5 GiB of free disk space is required for installation.'

version=$(python3 -c 'import json; print(json.load(open("setup/settings.json"))["app"]["version"])') ||
  fail 'could not determine the eNMS version.'
if $registry; then
  # A release manifest contains public metadata only, never shell syntax or secrets.
  [[ -r deploy/compose.registry.yml ]] || fail 'missing registry Compose overlay.'
  manifest=$(python3 - "$version" <<'PYRELEASE'
import json
import re
import sys
from pathlib import Path

data = json.loads(Path("enms-release.json").read_text(encoding="utf-8"))
if (data.get("schema_version") != 1 or data.get("version") != sys.argv[1]
        or data.get("platform") != "linux/amd64"
        or not re.fullmatch(r"[0-9a-f]{40}", data.get("revision", ""))):
    raise SystemExit("Invalid release metadata.")
for key, repo in (
    ("app_image", "ghcr.io/saneisaya/docker-enms"),
    ("scheduler_image", "ghcr.io/saneisaya/docker-enms-scheduler"),
):
    if not re.fullmatch(re.escape(repo) + r"@sha256:[0-9a-f]{64}", data.get(key, "")):
        raise SystemExit("Invalid digest-pinned release image.")
print(data["revision"])
print(data["app_image"])
print(data["scheduler_image"])
PYRELEASE
  ) || fail 'missing or invalid enms-release.json; obtain the matching release bundle.'
  mapfile -t registry_values <<<"$manifest"
  revision=${registry_values[0]}
  export ENMS_REGISTRY_APP_IMAGE=${registry_values[1]}
  export ENMS_REGISTRY_SCHEDULER_IMAGE=${registry_values[2]}
  architecture=$(docker info --format '{{.Architecture}}') || fail 'could not determine Docker server architecture.'
  [[ $architecture == x86_64 || $architecture == amd64 ]] || fail 'this release bundle requires a linux/amd64 Docker server.'
  distribution=registry
  default_backend=sqlite
else
  top=$(git rev-parse --show-toplevel 2>/dev/null) ||
    fail 'source installation requires a Git checkout.'
  [[ $(cd -- "$top" && pwd -P) == "$root" ]] || fail 'the installer is not at the Git checkout root.'
  revision=$(git rev-parse --verify HEAD) || fail 'could not determine the source revision.'
  distribution=source
  default_backend=mariadb
fi
export ENMS_SOURCE_REVISION=$revision

if [[ ! -e .env && ! -L .env ]]; then
  # Match Compose's project-name normalization for a checkout without .env.
  project=${COMPOSE_PROJECT_NAME-}
  if [[ -z $project ]]; then
    project=$(python3 -c 'import pathlib, re; print(re.sub(r"[^a-z0-9_-]", "", pathlib.Path.cwd().name.lower()).lstrip("_-"))')
  fi
  [[ $project =~ ^[a-z0-9][a-z0-9_-]*$ ]] ||
    fail 'cannot determine this Compose project; set a valid COMPOSE_PROJECT_NAME.'
  label="label=com.docker.compose.project=$project"
  containers=$(docker ps --all --quiet --filter "$label") || fail 'could not check for existing containers.'
  volumes=$(docker volume ls --quiet --filter "$label") || fail 'could not check for existing volumes.'
  networks=$(docker network ls --quiet --filter "$label") || fail 'could not check for existing networks.'
  [[ -z $containers && -z $volumes && -z $networks ]] ||
    fail 'this Compose project already has state but .env is missing; restore the original .env from a protected backup.'
  ENMS_INSTALL_PROJECT="$project" ENMS_INSTALL_BACKEND="${requested_backend:-$default_backend}" python3 - <<'PY' || fail 'could not create a protected .env; check the checkout permissions and existing file.'
from base64 import urlsafe_b64encode
from pathlib import Path
from secrets import token_bytes, token_hex
import os
import tempfile

keys = {
    "ENMS_DB_ROOT_PASSWORD", "ENMS_DB_PASSWORD", "SCHEDULER_DB_ROOT_PASSWORD",
    "SCHEDULER_DB_PASSWORD", "ENMS_REDIS_PASSWORD", "ENMS_ADMIN_PASSWORD",
    "ENMS_SECRET_KEY", "FERNET_KEY", "SCHEDULER_API_TOKEN",
}
values = {}
for key in sorted(keys):
    if key == "FERNET_KEY":
        values[key] = urlsafe_b64encode(token_bytes(32)).decode()
    else:
        value = token_hex(32)
        while value in values.values():
            value = token_hex(32)
        values[key] = value
text = Path(".env.example").read_text(encoding="utf-8")
lines = []
seen = set()
for line in text.splitlines():
    key, sep, value = line.partition("=")
    if key == "ENMS_APP_DB_BACKEND":
        line = f"{key}={os.environ['ENMS_INSTALL_BACKEND']}"
    if key in keys:
        if not sep or value or key in seen:
            raise SystemExit("Invalid blank secret template; refusing to create .env.")
        seen.add(key)
        line = f"{key}={values[key]}"
    lines.append(line)
if seen != keys:
    raise SystemExit("Incomplete secret template; refusing to create .env.")
# Link the complete 0600 temporary file into place without replacing an
# existing .env, including a symlink that appeared after the preflight.
fd, name = tempfile.mkstemp(prefix=".env.install-", dir=".")
try:
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        output.write("\n".join(lines) + f"\nCOMPOSE_PROJECT_NAME={os.environ['ENMS_INSTALL_PROJECT']}\n")
        output.flush()
        os.fsync(output.fileno())
    os.link(name, ".env", follow_symlinks=False)
finally:
    os.unlink(name)
PY
fi

if grep -q '^COMPOSE_PROJECT_NAME=' .env; then
  unset COMPOSE_PROJECT_NAME
fi
python3 - <<'PY' || fail 'restore the original protected .env or repair its permissions; no secrets were replaced.'
import os
import stat

st = os.lstat(".env")
if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o600:
    raise SystemExit(".env must be a regular file owned by the installer user with mode 0600.")
PY

backend=$(python3 - <<'PY'
from pathlib import Path
entries = [line.partition("=")[2].strip() for line in Path(".env").read_text().splitlines()
           if line.partition("=")[0].strip() == "ENMS_APP_DB_BACKEND"]
if not entries:
    entries = ["mariadb"]
if len(entries) != 1 or entries[0] not in ("mariadb", "sqlite"):
    raise SystemExit("Invalid or duplicate ENMS_APP_DB_BACKEND in .env")
print(entries[0])
PY
) || fail 'use a single valid application database backend in the protected .env.'
[[ -z $requested_backend || $requested_backend == "$backend" ]] ||
  fail 'refusing to change an existing application database. Follow the SQLite acceptance or database migration runbook.'
if [[ $backend == sqlite ]]; then
  compose+=(-f "$root/deploy/compose.sqlite.yml")
fi
if $registry; then
  compose+=(-f "$root/deploy/compose.registry.yml")
fi
"${compose[@]}" config --quiet >/dev/null 2>&1 ||
  fail 'invalid or incomplete Compose configuration; fix .env without replacing existing secrets. SQLite also requires Compose 2.24.4 or later.'
app_container=$("${compose[@]}" ps --all --quiet enms) ||
  fail 'could not safely identify the existing application container.'
if [[ -n $app_container ]]; then
  observed=$(docker inspect --format '{{range .Config.Env}}{{if eq . "ENMS_SQLITE_ACCEPTANCE=1"}}acceptance{{else if eq . "DATABASE_URL=sqlite:////var/lib/enms/sqlite/application.db"}}sqlite{{end}}{{end}}' "$app_container") ||
    fail 'could not verify the existing application database.'
  [[ $observed != *acceptance* ]] ||
    fail 'this is an isolated acceptance deployment; keep using the explicit acceptance Compose files.'
  [[ ${observed:-mariadb} == "$backend" ]] ||
    fail 'the running application uses a different backend; no containers were changed.'
fi
printf 'Installing eNMS %s (%s application database) from %s revision %s.\n' "$version" "$backend" "$distribution" "$revision"
if $registry; then
  # Check the effective Compose model, not just the release metadata.
  "${compose[@]}" config --format json | python3 -c 'import json, os, sys; c=json.load(sys.stdin)["services"]; assert c["enms"]["image"]==os.environ["ENMS_REGISTRY_APP_IMAGE"] and not c["enms"].get("build"); assert c["enms-scheduler"]["image"]==os.environ["ENMS_REGISTRY_SCHEDULER_IMAGE"] and not c["enms-scheduler"].get("build")' || fail 'registry overlay does not match the release manifest.'
  # Refuse replacing an existing deployment with another release implicitly.
  for service in enms enms-scheduler; do
    existing=$("${compose[@]}" ps --all --quiet "$service") || fail 'could not identify existing service.'
    if [[ -n $existing ]]; then
      installed=$(docker inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$existing") ||
        fail 'could not check existing release revision.'
      [[ $installed == "$revision" ]] ||
        fail 'existing service uses another revision; use the backed-up upgrade procedure.'
    fi
  done
  "${compose[@]}" pull enms enms-scheduler ||
    fail 'registry download failed; verify access and the published manifest. Existing state is unchanged.'
  for image in "$ENMS_REGISTRY_APP_IMAGE" "$ENMS_REGISTRY_SCHEDULER_IMAGE"; do
    installed=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image") ||
      fail 'could not read the pulled image revision.'
    [[ $installed == "$revision" ]] || fail 'pulled registry image revision does not match the manifest.'
  done
  "${compose[@]}" up -d --no-build --wait --wait-timeout 240 ||
    fail 'registry stack startup failed. Keep .env and volumes; inspect the failing service logs.'
else
  "${compose[@]}" up -d --build --wait --wait-timeout 240 ||
    fail 'build or startup failed. Run docker compose ps and inspect the failing service logs; keep .env and volumes.'
fi
if $demo; then
  "${compose[@]}" exec -T enms python -m flask --app eNMS.server:server demo-import ||
    fail 'eNMS started, but the demo import failed. Review the message above before retrying.'
fi
binding=$("${compose[@]}" port enms 5000) || fail 'the stack is healthy, but the published port could not be determined.'
binding=${binding%%$'\n'*}
port=${binding##*:}
host=${binding%:*}
case "$host" in ''|0.0.0.0) host=127.0.0.1 ;; '[::]') host='[::1]' ;; esac
[[ $port =~ ^[0-9]+$ ]] || fail 'the stack is healthy, but the published port could not be determined.'
printf 'eNMS %s is healthy: http://%s:%s\n' "$version" "$host" "$port"
printf '%s\n' 'New database only: user admin; read ENMS_ADMIN_PASSWORD privately in the protected .env on this host.' \
  'For an existing database, use your current administrator password.'
