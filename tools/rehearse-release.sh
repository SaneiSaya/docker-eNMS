#!/usr/bin/env bash
# Run as root during an idle job window. Only the eNMS Compose application is affected.
set -Eeuo pipefail
umask 077
cd /opt/docker/docker-enms
[[ $EUID == 0 && $(hostname -s) == "${1:?Pass expected short hostname}" ]]
exec 9>/run/enms-release.lock
flock -n 9
rev=d0a094d9f71bcd48981eb43dfbf131a9d8b39168
stamp=$(date -u +%Y%m%d%H%M%S)
b=$(mktemp -d /root/enms-release-"$stamp".XXXXXX)
echo "Private recovery directory: $b"
trap 'echo "Stopped at line $LINENO. See $b" >&2' ERR
app=$(docker compose ps -q enms)
sched=$(docker compose ps -q enms-scheduler)
mysql=$(docker compose ps -q scheduler-db)
db=$(docker compose ps -q db)
for id in "$app" "$sched" "$mysql" "$db"; do
    [[ -n $id && $(docker inspect -f '{{.State.Health.Status}}' "$id") == healthy ]]
done
docker compose config --format json > "$b/compose.json"
docker inspect "$app" "$sched" > "$b/live.json"
python3 - "$b" <<'PY'
import json,sys,pathlib,os
b=pathlib.Path(sys.argv[1])
c=json.loads((b/'compose.json').read_text())
mounts=[]
for item in json.loads((b/'live.json').read_text()):
    labels=item['Config']['Labels']
    name=labels['com.docker.compose.service']
    assert c['name']==labels['com.docker.compose.project']
    service=c['services'][name]
    env=dict(s.split('=',1) for s in item['Config']['Env'])
    changes=[k for k,v in service['environment'].items() if v is not None and str(v)!=env.get(k)]
    if changes: sys.exit('Configuration differs for '+name+' keys: '+','.join(changes))
    actual={m['Destination']:m for m in item['Mounts']}
    desired={m['target']:m for m in service['volumes']}
    assert actual.keys()==desired.keys(), 'Mount list differs from live container'
    for target,vol in desired.items():
        src=vol['source']
        m=actual[target]
        if vol['type']=='volume':
            assert c['volumes'][src]['name']==m['Name']
        else:
            assert os.path.realpath(src)==m['Source']
        if target!='/run/enms-migration-evidence': mounts.append(m['Source'])
    if name=='enms':
        assert env['DATABASE_URL']=='sqlite:////var/lib/enms/sqlite/application.db', 'Unexpected application database'
        assert actual['/eNMS/files']['Source']==os.path.abspath('eNMS/files')
        (b/'sqlite-path').write_text(actual['/var/lib/enms/sqlite']['Source']+'/application.db')
(b/'mounts').write_bytes(b''.join(os.fsencode(x.lstrip('/'))+b'\0' for x in mounts))
PY
python3 - "$b" <<'PYSPACE'
import os,sys,pathlib,shutil,subprocess
b=pathlib.Path(sys.argv[1])
size=sum(int(subprocess.check_output(['du','-sb','/'+os.fsdecode(x)]).split()[0]) for x in (b/'mounts').read_bytes().split(bytes([0])) if x)
if shutil.disk_usage(b).free < size*2 + 10*1024**3: sys.exit("Insufficient space for build and backup reserve")
PYSPACE
git fetch origin develop
git merge-base --is-ancestor "$rev" FETCH_HEAD
git bundle create "$b/source.bundle" HEAD --branches
git bundle verify "$b/source.bundle" >"$b/bundle.log" 2>&1
git diff HEAD --binary >"$b/local.patch"
cp -a .env "$b/"
cp -a docker-compose.yml "$b/"
docker compose config --images > "$b/previous-images"
mkdir "$b/src"
git archive "$rev" | tar -x -C "$b/src"
tag=enms-test:$stamp
stag=enms-scheduler-test:$stamp
old=enms-rollback:$stamp
sold=enms-scheduler-rollback:$stamp
echo "Building clean revision $rev while services remain online"
for pair in "Dockerfile:$tag" "Dockerfile-Scheduler:$stag"; do
    docker build --build-arg ENMS_SOURCE_REVISION="$rev" -f "$b/src/${pair%%:*}" -t "${pair#*:}" "$b/src" >"$b/${pair%%:*}.log" 2>&1 || {
        tail -25 "$b/${pair%%:*}.log"; exit 1; }
done
docker run --rm --network none --entrypoint python "$tag" /eNMS/.github/tests/standard-reports.py
docker run --rm --network none --entrypoint python "$tag" /eNMS/.github/tests/ansible-release.py
for image in "$tag" "$stag"; do
    docker image inspect "$image" >/dev/null
done
echo "Saving original pilot overlay and scheduler image"
docker commit "$app" "$old" >/dev/null
docker image tag "$(docker inspect -f '{{.Image}}' "$sched")" "$sold"
docker image save "$old" "$sold" | gzip -1 >"$b/images.tar.gz"
gzip -t "$b/images.tar.gz"
for mode in test rollback; do
    a=$tag; s=$stag
    if [[ $mode == rollback ]]; then a=$old; s=$sold; fi
    printf 'services:\n  enms:\n    image: %s\n  enms-scheduler:\n    image: %s\n' "$a" "$s" >"$b/$mode.yml"
done
# Use original Compose files and environment, adding only image overrides.
files=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.config_files"}}' "$app")
project=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$app")
IFS=, read -ra paths <<<"$files"
cmd=(docker compose -p "$project")
mkdir "$b/config"
for i in "${!paths[@]}"; do
    cp -a "${paths[i]}" "$b/config/$i.yml"
    cmd+=(-f "${paths[i]}")
done
printf '#!/usr/bin/env bash\nset -eu\ncd %q\nexec ' "$PWD" >"$b/compose"
printf '%q ' "${cmd[@]}" >>"$b/compose"
printf '%s\n' '-f "$(dirname "$0")/$1.yml" "${@:2}"' >>"$b/compose"
chmod 700 "$b/compose"
"$b/compose" test config --format json > "$b/candidate.json"
python3 - "$b" <<'PY'
import sys,json,pathlib
b=pathlib.Path(sys.argv[1])
a,c=[json.loads((b/p).read_text()) for p in ('compose.json','candidate.json')]
for s in ('enms','enms-scheduler'):
    for cfg in (a,c): cfg['services'][s].pop('image',None)
assert a==c, 'Unexpected changes in compose configuration'
PY
cat >"$b/rollback.sh" <<'EOF'
#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
./compose rollback stop -t 90 enms-scheduler
./compose rollback up --no-deps --no-build --pull never --force-recreate --wait --wait-timeout 180 -d enms
./compose rollback up --no-deps --no-build --pull never --force-recreate --wait --wait-timeout 180 -d enms-scheduler
echo 'Original pilot images healthy. No data files reverted.'
EOF
chmod 700 "$b/rollback.sh"
echo "Rollback: $b/rollback.sh"
[[ $(docker compose ps -q enms) == "$app" && $(docker compose ps -q enms-scheduler) == "$sched" ]]
stage=backup
recover(){
    trap - ERR INT TERM
    echo "Failure at $stage. Recovery directory $b" >&2
    if [[ $stage == backup ]]; then
        docker start "$app" "$sched"
    else
        "$b/rollback.sh"
    fi
    exit 1
}
trap recover ERR INT TERM
echo 'Pausing scheduler and application for the consistent backup'
docker stop -t 90 "$sched"
docker stop -t 90 "$app"
docker exec "$mysql" sh -ec 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysqldump -uroot --single-transaction --no-tablespaces --routines --events --triggers --databases scheduler' | gzip >"$b/scheduler.sql.gz"
docker exec "$db" sh -ec 'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb-dump -uroot --single-transaction --routines --events --triggers --databases enms' | gzip >"$b/mariadb.sql.gz"
for dump in "$b"/*.sql.gz; do gzip -t "$dump"; gzip -dc "$dump" | tail -5 | grep 'Dump completed'; done
tar --numeric-owner --acls --xattrs -C / -czf "$b/runtime.tar.gz" --null -T "$b/mounts"
tar -tzf "$b/runtime.tar.gz" >/dev/null
python3 - "$b" <<'PY'
import sqlite3,pathlib,sys
root=pathlib.Path(sys.argv[1])
db=sqlite3.connect(pathlib.Path((root/'sqlite-path').read_text()).as_uri()+'?mode=ro',uri=True)
out=sqlite3.connect(root/'application.db')
db.backup(out)
assert out.execute('pragma integrity_check').fetchall()==[('ok',)]
assert 'named_credential_id' in [r[1] for r in out.execute('pragma table_info(ansible_playbook_service)')]
print('SQLite verified. Ansible services:',out.execute('select count(*) from ansible_playbook_service').fetchone()[0])
PY
(cd "$b" && sha256sum *.gz application.db source.bundle .env compose.json config/* >SHA256SUMS && sha256sum -c SHA256SUMS)
echo 'Backups verified. Starting release images'
stage=cutover
for service in enms enms-scheduler; do
    "$b/compose" test up --no-build --no-deps --pull never -d --force-recreate --wait --wait-timeout 180 "$service"
done
"$b/compose" test exec -T enms python - <<'PY'
from urllib.request import urlopen
from pathlib import Path
import os
for url in ['http://127.0.0.1:5000/login',os.environ['SCHEDULER_ADDR'].rstrip('/')+'/healthz']:
    assert urlopen(url,timeout=8).status==200
assert Path('/eNMS/files/playbooks/linux_health_check.yml').is_file()
PY
"$b/compose" test exec -T enms sh -ec 'cd /eNMS/files/playbooks; ansible-playbook --syntax-check -i localhost, linux_health_check.yml'
for pair in "enms:$tag" "enms-scheduler:$stag"; do
    current=$("$b/compose" test ps -q "${pair%%:*}")
    test "$(docker inspect -f '{{.Image}}' "$current")" = "$(docker image inspect -f '{{.Id}}' "${pair#*:}")"
done
trap - ERR INT TERM
"$b/compose" test ps
echo "Release rehearsal healthy. Use $b/compose test for subsequent Compose commands."
echo "Rollback images: $b/rollback.sh"
