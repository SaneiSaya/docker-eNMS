#!/usr/bin/env bash
# Upgrade the first PR 60 pilot in place. Never recreate the customized container.
set -Eeuo pipefail
umask 077
cd "$(git rev-parse --show-toplevel)"
base=f948b64c9ba14e12e98041edcf1f92ab2356dd96
rev=$(git rev-parse --verify "$1^{commit}")
git merge-base --is-ancestor "$base" "$rev"
id=$(docker compose ps -q enms)
test -n "$id"
[[ $(docker inspect -f '{{.State.Health.Status}}' "$id") == healthy ]]
dir=$(mktemp -d /root/enms-report-upgrade.XXXXXXXX)
echo "Staging: $dir"
mkdir -p "$dir/old" "$dir/new/eNMS" "$dir/new/.github/tests"
for f in runner.py standard_reports.py; do
    docker cp "$id:/eNMS/eNMS/$f" "$dir/old/$f"
    git show "$base:eNMS/$f" > "$dir/base"
    git show "$rev:eNMS/$f" > "$dir/pr"
    cp -p "$dir/old/$f" "$dir/new/eNMS/$f"
    if [[ $f == standard_reports.py ]]; then
        cmp "$dir/old/$f" "$dir/base"
    else
        grep -q 'openssh_key' "$dir/old/$f"
        grep -q 'def standard_report' "$dir/old/$f"
    fi
    git merge-file "$dir/new/eNMS/$f" "$dir/base" "$dir/pr"
    chmod --reference="$dir/old/$f" "$dir/new/eNMS/$f"
done
git show "$rev:.github/tests/standard-reports.py" > "$dir/new/.github/tests/standard-reports.py"
(cd "$dir/new" && python3 -m compileall -q eNMS && python3 .github/tests/standard-reports.py)
cat > "$dir/rollback.sh" <<EOF
#!/usr/bin/env bash
set -eu
cd "$dir"
id="$id"
EOF
cat >> "$dir/rollback.sh" <<'EOF'
docker stop -t 60 "$id" >/dev/null
for f in runner.py standard_reports.py; do
    docker cp "old/$f" "$id:/eNMS/eNMS/$f"
done
docker start "$id" >/dev/null
for ((i=0;i<60;i++)); do
    if [[ $(docker inspect -f '{{.State.Health.Status}}' "$id") == healthy ]]; then
        echo 'Original pilot restored and healthy'
        exit 0
    fi
    sleep 3
done
echo 'Rollback health check failed' >&2
exit 1
EOF
chmod 700 "$dir/rollback.sh"
echo "Rollback: $dir/rollback.sh"
if [[ ${2:-} != --apply ]]; then echo 'Preflight only'; exit 0; fi
test "$(docker compose ps -q enms)" = "$id"
trap 'trap - ERR INT TERM; bash "$dir/rollback.sh"; exit 1' ERR INT TERM
docker stop -t 60 "$id" >/dev/null
for f in runner.py standard_reports.py; do
    docker cp "$dir/new/eNMS/$f" "$id:/eNMS/eNMS/$f"
done
docker start "$id" >/dev/null
for ((i=0;i<60;i++)); do
    if [[ $(docker inspect -f '{{.State.Health.Status}}' "$id") == healthy ]] &&
       docker exec "$id" curl -fsS --max-time 5 http://127.0.0.1:5000/login >/dev/null; then
        for f in runner.py standard_reports.py; do
            docker cp "$id:/eNMS/eNMS/$f" "$dir/check-$f"
            cmp "$dir/new/eNMS/$f" "$dir/check-$f"
        done
        trap - ERR INT TERM
        echo "Updated report pilot healthy. Rollback: $dir/rollback.sh"
        exit 0
    fi
    sleep 3
done
echo 'Startup failed, restoring previous pilot' >&2
false
