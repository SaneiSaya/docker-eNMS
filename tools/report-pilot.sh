#!/usr/bin/env bash
# Run from the customized checkout with the PR commit and its base fetched.
set -Eeuo pipefail
umask 077
rev=$(git rev-parse --verify "$1^{commit}")
base=565ae25223ae100934d6a73e19ef14582569faf9
git merge-base --is-ancestor "$base" "$rev"
cd "$(git rev-parse --show-toplevel)"
id=$(docker compose ps -q enms)
test -n "$id"
[[ $(docker inspect -f '{{.State.Health.Status}}' "$id") == healthy ]]
dir=$(mktemp -d /root/enms-report-pilot.XXXXXXXX)
echo "Backup and staging directory: $dir"
service=eNMS/models/services/miscellaneous/ansible_playbook.py
files=(eNMS/variables.py eNMS/static/js/workflowBuilder.js eNMS/runner.py "$service")
docker exec "$id" test ! -e /eNMS/eNMS/standard_reports.py
for file in "${files[@]}"; do
    mkdir -p "$dir/old/$(dirname "$file")" "$dir/new/$(dirname "$file")"
    docker cp "$id:/eNMS/$file" "$dir/old/$file"
    cmp "$file" "$dir/old/$file"
    cp -p "$dir/old/$file" "$dir/new/$file"
    if [[ $file == "$service" ]]; then
        [[ $(git hash-object "$file") == e2eb785a9531ec919724878b2bd745beffacef81 ]]
        git show "$rev:tools/report-callback.patch" | (cd "$dir/new" && git apply --no-index -)
    else
        git show "$base:$file" > "$dir/base"
        git show "$rev:$file" > "$dir/pr"
        git merge-file "$dir/new/$file" "$dir/base" "$dir/pr"
    fi
    chmod --reference="$dir/old/$file" "$dir/new/$file"
done
git show "$rev:eNMS/standard_reports.py" > "$dir/new/eNMS/standard_reports.py"
mkdir -p "$dir/new/.github/tests"
git show "$rev:.github/tests/standard-reports.py" > "$dir/new/.github/tests/standard-reports.py"
grep -q 'openssh_key' "$dir/new/eNMS/runner.py"
(cd "$dir/new" && python3 -m compileall -q eNMS && python3 .github/tests/standard-reports.py)
# Preserve file access for the application even when the operator uses umask 077.
chmod 644 "$dir/new/eNMS/standard_reports.py"
cat > "$dir/rollback.sh" <<EOF
#!/usr/bin/env bash
set -eu
cd "$dir"
id="$id"
EOF
cat >> "$dir/rollback.sh" <<'EOF'
docker stop -t 60 "$id" >/dev/null
while IFS= read -r file; do docker cp "$file" "$id:/eNMS/${file#old/}"; done < <(find old -type f)
docker start "$id" >/dev/null
docker exec "$id" rm -f /eNMS/eNMS/standard_reports.py
EOF
chmod 700 "$dir/rollback.sh"
echo "Rollback: $dir/rollback.sh"
if [[ ${2:-} != --apply ]]; then echo 'Preflight only'; exit 0; fi
test "$(docker compose ps -q enms)" = "$id"
trap 'trap - ERR INT TERM; bash "$dir/rollback.sh"; exit 1' ERR INT TERM
docker stop -t 60 "$id" >/dev/null
for file in "${files[@]}" eNMS/standard_reports.py; do
    docker cp "$dir/new/$file" "$id:/eNMS/$file"
done
docker start "$id" >/dev/null
for ((i=0;i<60;i++)); do
    if [[ $(docker inspect -f '{{.State.Health.Status}}' "$id") == healthy ]] &&
       docker exec "$id" curl -fsS --max-time 5 http://127.0.0.1:5000/login >/dev/null; then
        trap - ERR INT TERM
        echo "Report pilot healthy. Temporary container overlay. Rollback: $dir/rollback.sh"
        exit 0
    fi
    sleep 3
done
echo 'Startup failed, restoring application files' >&2
false
