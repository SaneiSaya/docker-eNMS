#!/usr/bin/env bash
# Integration fixture only: run against a disposable, newly installed Compose project.
set -euo pipefail
snapshot="/tmp/enms-demo-ci-state-${RANDOM}-${RANDOM}.json"
before_env=$(sha256sum .env)
jobs_count() {
    docker compose exec -T scheduler-db sh -ec '
        export MYSQL_PWD="$MYSQL_PASSWORD"
        mysql -u "$MYSQL_USER" -D "$MYSQL_DATABASE" -N -e "SELECT COUNT(*) FROM apscheduler_jobs"
    '
}
check() {
    docker compose exec -T enms python - "$1" "$snapshot" < .github/tests/compose-demo-smoke.py
}
import_demo() {
    docker compose exec -T enms python -m flask --app eNMS.server:server demo-import "$@"
}
cleanup() {
    docker compose exec -T enms rm -f -- "$snapshot" >/dev/null 2>&1 || true
}
trap cleanup EXIT
if [[ ${1:-} == --verify-fresh-demo ]]; then
    check verify-fresh-demo
    test "$(jobs_count)" = 0
    printf '%s\n' "A fresh --demo installation includes upstream data without putting jobs on the scheduler."
    exit 0
fi
check record-clean
before_jobs=$(jobs_count)
check seed-collision
if import_demo --existing; then
    printf '%s\n' "An existing device with a colliding name should have prevented demo import." >&2
    exit 1
fi
check verify-collision
check replace-collision-with-existing
if import_demo; then
    printf '%s\n' "An installation with existing inventory should require --existing." >&2
    exit 1
fi
check verify-admission
import_demo --existing
check verify-demo
import_demo --existing
check verify-demo
test "$before_env" = "$(sha256sum .env)"
test "$before_jobs" = "$(jobs_count)"
printf '%s\n' "Clean default, collision refusal, preserved records and credentials, and repeat demo import passed; no demo tasks were scheduled."
