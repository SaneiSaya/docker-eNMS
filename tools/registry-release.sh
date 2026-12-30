#!/usr/bin/env bash
# Hosted CI only. Never publish a live container or a local/dirty checkout.
set -Eeuo pipefail
umask 077
[[ ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == SaneiSaya/docker-eNMS ]] ||
  { echo 'Run only in the repository hosted CI.' >&2; exit 1; }
cd "$(git rev-parse --show-toplevel)"
revision=$(git rev-parse HEAD)
[[ $revision =~ ^[0-9a-f]{40}$ ]]
version=$(python3 -c 'import json;print(json.load(open("setup/settings.json"))["app"]["version"])')
[[ $version =~ ^4\.6\.[0-9]+$ ]]
app_local=enms:registry-validation
scheduler_local=enms-scheduler:registry-validation
app_repo=ghcr.io/saneisaya/docker-enms
scheduler_repo=ghcr.io/saneisaya/docker-enms-scheduler
scratch=$(mktemp -d "${RUNNER_TEMP:?}/enms-registry.XXXXXX")
active_project=
active_dir=
active_backend=
fixture_env=
cleanup_stack() {
  if [[ -n $active_project && -n $active_dir && -f $fixture_env ]]; then
    local -a cmd=(docker compose -p "$active_project" --project-directory "$active_dir" --env-file "$fixture_env" -f "$active_dir/docker-compose.yml")
    [[ $active_backend != sqlite ]] || cmd+=(-f "$active_dir/deploy/compose.sqlite.yml")
    cmd+=(-f "$active_dir/deploy/compose.registry.yml")
    "${cmd[@]}" down --volumes --remove-orphans
  fi
  active_project= active_dir= active_backend= fixture_env=
}
cleanup() {
  cleanup_stack || true
  rm -rf -- "$scratch"
}
trap cleanup EXIT

test_local() {
  mkdir "$scratch/source"
  git archive "$revision" | tar -x -C "$scratch/source"
  docker build --no-cache --platform linux/amd64 --build-arg ENMS_SOURCE_REVISION="$revision" \
    --label org.opencontainers.image.source=https://github.com/SaneiSaya/docker-eNMS \
    --label org.opencontainers.image.version="$version" -t "$app_local" -f "$scratch/source/Dockerfile" "$scratch/source"
  docker build --no-cache --platform linux/amd64 --build-arg ENMS_SOURCE_REVISION="$revision" \
    --label org.opencontainers.image.source=https://github.com/SaneiSaya/docker-eNMS \
    --label org.opencontainers.image.version="$version" -t "$scheduler_local" -f "$scratch/source/Dockerfile-Scheduler" "$scratch/source"
  for image in "$app_local" "$scheduler_local"; do
    [[ $(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image") == "$revision" ]]
  done
  export ENMS_REGISTRY_APP_IMAGE=$app_local ENMS_REGISTRY_SCHEDULER_IMAGE=$scheduler_local
  active_dir=$scratch/source
  active_project=enmsregistryci${GITHUB_RUN_ID}${GITHUB_RUN_ATTEMPT}
  active_backend=mariadb
  fixture_env=$scratch/fixture.env
  python3 .github/tests/compose-test-env.py "$fixture_env"
  local -a cmd=(docker compose -p "$active_project" --project-directory "$active_dir" --env-file "$fixture_env" -f "$active_dir/docker-compose.yml" -f "$active_dir/deploy/compose.registry.yml")
  "${cmd[@]}" config --format json | python3 -c 'import json,os,sys; s=json.load(sys.stdin)["services"]; assert s["enms"]["image"]==os.environ["ENMS_REGISTRY_APP_IMAGE"] and not s["enms"].get("build"); assert s["enms-scheduler"]["image"]==os.environ["ENMS_REGISTRY_SCHEDULER_IMAGE"] and not s["enms-scheduler"].get("build")'
  "${cmd[@]}" up -d --no-build --wait --wait-timeout 240
  before=$("${cmd[@]}" exec -T enms python .github/tests/compose-full-smoke.py seed)
  "${cmd[@]}" up -d --no-build --force-recreate --wait --wait-timeout 240 enms enms-scheduler
  after=$("${cmd[@]}" exec -T enms python .github/tests/compose-full-smoke.py recreate)
  [[ $before == "$after" ]]
  cleanup_stack
  echo "PASS: both locally built images tested without rebuilding via Compose."
}

push_image() {
  local local_image=$1 repo=$2 tag=$3 output digest image_id
  image_id=$(docker image inspect -f '{{.Id}}' "$local_image")
  [[ $(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$local_image") == "$revision" ]]
  docker tag "$local_image" "$repo:$tag"
  output=$(docker push "$repo:$tag" 2>&1) || { printf '%s\n' "$output" >&2; return 1; }
  printf '%s\n' "$output" >&2
  digest=$(sed -nE 's/^.*digest: (sha256:[0-9a-f]{64}) size: [0-9]+$/\1/p' <<<"$output" | tail -n1)
  [[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || return 1
  docker pull "$repo@$digest" >&2
  [[ $(docker image inspect -f '{{.Id}}' "$repo@$digest") == "$image_id" ]]
  printf '%s@%s\n' "$repo" "$digest"
}

publish() {
  if [[ ${GITHUB_EVENT_NAME:-} == push ]]; then
    printf '%s\n' v4.6.5-r2 | cmp - .github/releases/v4.6.5-r2
    [[ ${GITHUB_SHA:-} == "$revision" ]] || exit 1
  fi
  [[ ( ${GITHUB_EVENT_NAME:-} == workflow_dispatch || ${GITHUB_EVENT_NAME:-} == push ) && ${GITHUB_REF:-} == refs/heads/public &&
     ${EXPECTED_REVISION:-} == "$revision" && ${GITHUB_RUN_ID:-} =~ ^[0-9]+$ &&
     ${GITHUB_RUN_ATTEMPT:-} =~ ^[0-9]+$ ]] ||
    { echo 'Publication requires an explicit release request on public with the exact source revision.' >&2; exit 1; }
  # Never reuse a mutable "latest" or rewrite the existing Git release tag.
  tag="$version-${revision:0:12}-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
  local app_ref scheduler_ref bundle
  app_ref=$(push_image "$app_local" "$app_repo" "$tag")
  scheduler_ref=$(push_image "$scheduler_local" "$scheduler_repo" "$tag")
  bundle="$scratch/bundle/enms-$tag"
  mkdir -p "$bundle/deploy" "$bundle/setup"
  local r1=enms-4.6.5-df560a837ac1-51492929834-2
  mkdir "$scratch/r1"
  (
    cd "$scratch/r1"
    for file in "$r1.tar.gz" enms-release.json SHA256SUMS; do
      curl -fsSL --retry 3 "https://github.com/SaneiSaya/docker-eNMS/releases/download/v4.6.5-r1/$file" -o "$file"
    done
    sha256sum -c SHA256SUMS
    tar -xzf "$r1.tar.gz"
    cmp enms-release.json "$r1/enms-release.json"
  )
  cp "$scratch/r1/enms-release.json" "$bundle/r1-release.json"
  cp tools/upgrade-r1.py docs/upgrade-r2.md "$bundle/"
  cp install.sh docker-compose.yml .env.example LICENSE.txt "$bundle/"
  cp deploy/compose.sqlite.yml "$bundle/deploy/"
  chmod 755 "$bundle/install.sh"
  python3 - "$bundle" "$version" "$revision" "$app_ref" "$scheduler_ref" <<'PY'
import json, sys
from pathlib import Path
bundle, version, revision, app, scheduler = sys.argv[1:]
root = Path(bundle)
(root / "setup/settings.json").write_text(json.dumps({"app": {"version": version}}) + "\n")
(root / "enms-release.json").write_text(json.dumps({
    "schema_version": 1, "version": version, "revision": revision,
    "platform": "linux/amd64", "app_image": app, "scheduler_image": scheduler,
}, indent=2) + "\n")
# Static digest refs make later Compose operations independent of shell variables.
(root / "deploy/compose.registry.yml").write_text(
    f"services:\n  enms:\n    image: {app}\n    build: !reset null\n    pull_policy: missing\n"
    f"  enms-scheduler:\n    image: {scheduler}\n    build: !reset null\n    pull_policy: missing\n")
(root / "README.txt").write_text(
    f"eNMS {version} (linux/amd64), source {revision}\n"
    "Fresh Linux installation (SQLite app, MySQL scheduler, Redis): ./install.sh --registry\n"
    "Optional MariaDB app database: ./install.sh --registry --app-db mariadb\n"
    "Requires Docker Engine, Compose >= 2.24.4, Python 3 and flock.\n"
    "Installer creates a protected .env, starts the stack and reports its local URL.\n"
    "Keep .env and volumes together; do not use down --volumes on your deployment.\n"
    "For an existing registry r1 installation read upgrade-r2.md before using upgrade-r1.py.\n"
    "Source and license: https://github.com/SaneiSaya/docker-eNMS\n")
PY
  # Exercise the actual shipping archive, including secret generation, both backends,
  # and authenticated scheduler callbacks. Disposable copies only; no secrets in bundle.
  for backend in mariadb sqlite; do
    active_dir="$scratch/test-$backend"
    cp -a "$bundle" "$active_dir"
    active_backend=$backend
    active_project=enmsregistry${backend}${GITHUB_RUN_ID}${GITHUB_RUN_ATTEMPT}
    fixture_env="$active_dir/.env"
    if [[ $backend == sqlite ]]; then
      (cd "$active_dir"; COMPOSE_PROJECT_NAME="$active_project" ./install.sh --registry)
      test -z "$(docker ps -q --filter "label=com.docker.compose.project=$active_project" --filter "label=com.docker.compose.service=db")"
    else
      (cd "$active_dir"; COMPOSE_PROJECT_NAME="$active_project" ./install.sh --registry --app-db mariadb)
    fi
    local -a cmd=(docker compose -p "$active_project" --project-directory "$active_dir" --env-file "$fixture_env" -f "$active_dir/docker-compose.yml")
    [[ $backend != sqlite ]] || cmd+=(-f "$active_dir/deploy/compose.sqlite.yml")
    cmd+=(-f "$active_dir/deploy/compose.registry.yml")
    [[ $(stat -c %a "$fixture_env") == 600 ]]
    "${cmd[@]}" exec -T enms python .github/tests/compose-full-smoke.py seed
    cleanup_stack
    active_dir="$scratch/upgrade-$backend"
    cp -a "$scratch/r1/$r1" "$active_dir"
    active_backend=$backend
    active_project=enmsupgrade${backend}${GITHUB_RUN_ID}${GITHUB_RUN_ATTEMPT}
    fixture_env="$active_dir/.env"
    (cd "$active_dir"; COMPOSE_PROJECT_NAME="$active_project" ./install.sh --registry --app-db "$backend")
    local -a testcmd=(docker compose -p "$active_project" --project-directory "$active_dir" --env-file "$fixture_env" -f "$active_dir/docker-compose.yml")
    [[ $backend != sqlite ]] || testcmd+=(-f "$active_dir/deploy/compose.sqlite.yml")
    testcmd+=(-f "$active_dir/deploy/compose.registry.yml")
    cp "$fixture_env" "$scratch/original.env"
    local state
    state=$("${testcmd[@]}" exec -T enms python .github/tests/compose-full-smoke.py seed)
    python3 "$bundle/upgrade-r1.py" "$active_dir"
    python3 "$bundle/upgrade-r1.py" "$active_dir" --apply
    python3 "$bundle/upgrade-r1.py" "$active_dir" --apply
    cmp "$fixture_env" "$scratch/original.env"
    [[ $state == "$("${testcmd[@]}" exec -T enms python .github/tests/compose-full-smoke.py recreate)" ]]
    python3 "$bundle/upgrade-r1.py" "$active_dir" --rollback --apply
    cmp "$fixture_env" "$scratch/original.env"
    [[ $state == "$("${testcmd[@]}" exec -T enms python .github/tests/compose-full-smoke.py recreate)" ]]
    cleanup_stack
  done
  mkdir -p "$GITHUB_WORKSPACE/registry-dist"
  [[ ! -e "$bundle/.env" ]]
  tar -C "$scratch/bundle" -czf "$GITHUB_WORKSPACE/registry-dist/enms-$tag.tar.gz" "enms-$tag"
  cp "$bundle/enms-release.json" "$GITHUB_WORKSPACE/registry-dist/"
  (cd "$GITHUB_WORKSPACE/registry-dist"; sha256sum "enms-$tag.tar.gz" enms-release.json > SHA256SUMS)
  echo "PASS: published and tested both digest-pinned fresh installations."
  echo "Package visibility may still be private. Verify anonymous pulls before publishing end-user instructions."
}

case "${1-}" in
  test) test_local ;;
  publish) publish ;;
  *) echo 'Usage: registry-release.sh test|publish' >&2; exit 1 ;;
esac

