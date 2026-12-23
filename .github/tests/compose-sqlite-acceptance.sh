#!/usr/bin/env bash
# Invoked only on a disposable GitHub Actions Compose project.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${COMPOSE_PROJECT_NAME:-} == enmsinstaller* ]]
base=(docker compose -f docker-compose.yml)
sqlite=(docker compose -f docker-compose.yml -f deploy/compose.sqlite.yml)
accept=("${sqlite[@]}" -f deploy/compose.sqlite-acceptance.yml)
fixture=.github/tests/compose-sqlite-state.py
# Fresh key for this synthetic CI job; never emit it or profile credentials.
export ENMS_CI_STATE_HMAC_KEY=$(python3 -c 'from secrets import token_hex;print(token_hex(32))')
files_fixture=.github/tests/compose-files-manager.py
env_state=$(sha256sum .env)
scheduler=$("${base[@]}" ps -q enms-scheduler)
scheduler_db=$("${base[@]}" ps -q scheduler-db)
[[ -n $scheduler && -n $scheduler_db ]]
case "${1-}" in
  persist)
    "${sqlite[@]}" exec -T enms python - seed < "$files_fixture"
    saved=$("${sqlite[@]}" exec -T -e ENMS_CI_STATE_HMAC_KEY enms python - snapshot < "$fixture")
    "${sqlite[@]}" up -d --no-deps --force-recreate --wait enms
    test "$saved" = "$("${sqlite[@]}" exec -T -e ENMS_CI_STATE_HMAC_KEY enms python - snapshot < "$fixture")"
    "${sqlite[@]}" exec -T enms python - login < "$fixture"
    "${sqlite[@]}" exec -T enms python - verify < "$files_fixture"
    ;;
  transition)
    maria=$("${base[@]}" ps -q db)
    [[ -n $maria ]]
    app_original=$("${base[@]}" ps -q enms)
    auth=$("${base[@]}" exec -T -e ENMS_CI_STATE_HMAC_KEY enms python - credential < "$fixture")
    mount=$("${base[@]}" ps -q db | xargs docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/mysql"}}{{.Name}}{{end}}{{end}}')
    [[ -n $mount ]]
    "${base[@]}" exec -T enms python - export < build/docker/sqlite-admin-transfer.py |
      "${accept[@]}" run --rm --no-deps -T enms python /eNMS/build/docker/sqlite-admin-transfer.py seed
    test "$app_original" = "$("${base[@]}" ps -q enms)"
    "${accept[@]}" up -d --no-deps --wait enms
    test "$auth" = "$("${accept[@]}" exec -T -e ENMS_CI_STATE_HMAC_KEY enms python - credential < "$fixture")"
    "${accept[@]}" exec -T enms python - login < "$fixture"
    "${accept[@]}" exec -T enms python - isolated < "$fixture"
    before=$("${accept[@]}" exec -T -e ENMS_CI_STATE_HMAC_KEY enms python - snapshot < "$fixture")
    "${accept[@]}" up -d --no-deps --force-recreate --wait enms
    test "$before" = "$("${accept[@]}" exec -T -e ENMS_CI_STATE_HMAC_KEY enms python - snapshot < "$fixture")"
    "${base[@]}" up -d --no-deps --wait enms
    test "$auth" = "$("${base[@]}" exec -T -e ENMS_CI_STATE_HMAC_KEY enms python - credential < "$fixture")"
    test "$maria" = "$("${base[@]}" ps -q db)"
    docker volume inspect "$mount" >/dev/null
    ;;
  *) exit 2 ;;
esac
test "$env_state" = "$(sha256sum .env)"
test "$scheduler" = "$("${base[@]}" ps -q enms-scheduler)"
test "$scheduler_db" = "$("${base[@]}" ps -q scheduler-db)"
printf '%s\n' "SQLite $1 checks passed; original database and scheduler state were not removed."
