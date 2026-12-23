#!/usr/bin/env bash
# Run as root during an idle job window. Only the eNMS Compose application is affected.
set -Eeuo pipefail
umask 077
cd /opt/docker/docker-enms
[[ $EUID == 0 && $(hostname -s) == "${1:?Pass expected short hostname}" ]]
unset COMPOSE_FILE COMPOSE_PROFILES SERVER_URL ENMS_FILES_SOURCE ENMS_MIGRATION_EVIDENCE_HOST_DIR
docker exec nginx-nginx-1 nginx -t
exec 9>/run/enms-release.lock
flock -n 9
rev=cf6c6bd876ee30017f800dd51c4e6e2628286567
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
git fetch origin refs/tags/v4.6.5
test "$(git rev-parse 'FETCH_HEAD^{commit}')" = "$rev"
echo "Verified v4.6.5 at $rev"
git bundle create "$b/source.bundle" HEAD --branches
git bundle verify "$b/source.bundle" >"$b/bundle.log" 2>&1
git diff HEAD --binary >"$b/local.patch"
cp -a .env "$b/"
cp -a docker-compose.yml "$b/"
docker compose config --images > "$b/previous-images"
mkdir "$b/src"
git archive "$rev" | tar -x -C "$b/src"
tag=enms-release:4.6.5
stag=enms-scheduler-release:4.6.5
old=enms-rollback:$stamp
sold=enms-scheduler-rollback:$stamp
echo "Building clean revision $rev while services remain online"
for pair in "Dockerfile:$tag" "Dockerfile-Scheduler:$stag"; do
    docker build --no-cache --build-arg ENMS_SOURCE_REVISION="$rev" -f "$b/src/${pair%%:*}" -t "${pair#*:}" "$b/src" >"$b/${pair%%:*}.log" 2>&1 || {
        tail -25 "$b/${pair%%:*}.log"; exit 1; }
done
docker run --rm --network none --entrypoint python "$tag" /eNMS/.github/tests/standard-reports.py
docker run --rm --network none --entrypoint python "$tag" /eNMS/.github/tests/ansible-release.py
for image in "$tag" "$stag"; do
    test "$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image")" = "$rev"
done
cp -p deploy/compose.release.yml deploy/compose.reverse-proxy.yml "$b/"
cmp "$b/compose.reverse-proxy.yml" "$b/src/deploy/compose.reverse-proxy.yml"
grep -q '^ENMS_FILES_SOURCE=./eNMS/files$' .env
docker run --rm --network none --entrypoint python "$tag" /eNMS/.github/tests/files-manager-regression.py
echo "Saving original pilot overlay and scheduler image"
docker commit "$app" "$old" >/dev/null
docker image tag "$(docker inspect -f '{{.Image}}' "$sched")" "$sold"
docker image save "$old" "$sold" | gzip -1 >"$b/images.tar.gz"
gzip -t "$b/images.tar.gz"
write_override() {
    cat > "$1" <<EOF
services:
  enms:
    image: $2
    pull_policy: never
    build: !reset null
  enms-scheduler:
    image: $3
    pull_policy: never
    build: !reset null
EOF
}
write_override "$b/final.yml" "$tag" "$stag"
write_override "$b/previous.yml" "$old" "$sold"
cp -p deploy/compose.{sqlite,migration-evidence,reverse-proxy}.yml "$b/"
docker compose -f "$PWD/docker-compose.yml" -f deploy/compose.sqlite.yml -f deploy/compose.reverse-proxy.yml -f deploy/compose.migration-evidence.yml -f "$b/final.yml" config --format json >"$b/candidate.json"
python3 - "$b" <<'PY'
import sys,json,pathlib
b=pathlib.Path(sys.argv[1])
a,c=[json.loads((b/p).read_text()) for p in ('compose.json','candidate.json')]
for s in ('enms','enms-scheduler'):
    for cfg in (a,c): cfg['services'][s].pop('image',None)
assert a==c, 'Unexpected changes in compose configuration'
app=c['services']['enms']
assert not app.get('ports') and 'reverse-proxy' in app['networks']
assert app['environment']['SERVER_URL'].startswith('https://')
PY
cat >"$b/rollback.sh" <<'EOF'
#!/usr/bin/env bash
set -eu
b=$(dirname "$(realpath "$0")")
cd /opt/docker/docker-enms
unset COMPOSE_FILE COMPOSE_PROFILES SERVER_URL ENMS_FILES_SOURCE ENMS_MIGRATION_EVIDENCE_HOST_DIR
cp "$b/previous.yml" deploy/compose.release.yml
docker compose stop -t 90 enms-scheduler
for svc in enms enms-scheduler; do
    docker compose up --no-deps --no-build --pull never --force-recreate --wait --wait-timeout 180 -d "$svc"
done
docker exec nginx-nginx-1 nginx -t
docker exec nginx-nginx-1 nginx -s reload
echo 'Original app snapshot and scheduler restored. Data volumes retained.'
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
        docker exec nginx-nginx-1 nginx -s reload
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
(cd "$b" && sha256sum *.gz application.db source.bundle .env compose.json *.yml >SHA256SUMS && sha256sum -c SHA256SUMS)
echo 'Backups verified. Starting release images'
stage=cutover
cp "$b/final.yml" deploy/compose.release.yml
docker compose config --format json > "$b/effective.json"
cmp "$b/effective.json" "$b/candidate.json"
for service in enms enms-scheduler; do
    docker compose up --no-build --no-deps --pull never -d --force-recreate --wait --wait-timeout 180 "$service"
done
docker compose exec -T enms python - <<'PY'
from urllib.request import urlopen
from pathlib import Path
import os
for url in ['http://127.0.0.1:5000/login',os.environ['SCHEDULER_ADDR'].rstrip('/')+'/healthz']:
    assert urlopen(url,timeout=8).status==200
assert Path('/eNMS/files/playbooks/linux_health_check.yml').is_file()
PY
docker compose exec -T enms sh -ec 'cd /eNMS/files/playbooks; ansible-playbook --syntax-check -i localhost, linux_health_check.yml'
for pair in "enms:$tag" "enms-scheduler:$stag"; do
    current=$(docker compose ps -q "${pair%%:*}")
    test "$(docker inspect -f '{{.Image}}' "$current")" = "$(docker image inspect -f '{{.Id}}' "${pair#*:}")"
done
test -z "$(docker port "$(docker compose ps -q enms)")"
docker exec nginx-nginx-1 nginx -t
docker exec nginx-nginx-1 nginx -s reload
sleep 2
url=$(docker compose exec -T enms printenv SERVER_URL)
curl --noproxy '*' -kfsS --retry 3 --retry-all-errors --max-time 15 --connect-to ::127.0.0.1:443 "${url%/}/static/js/automation.js" -o "$b/served.js"
cmp "$b/served.js" "$b/src/eNMS/static/js/automation.js"
for file in server.py runner.py standard_reports.py models/services/miscellaneous/ansible_playbook.py; do
    docker compose exec -T enms cat "/eNMS/eNMS/$file" | cmp - "$b/src/eNMS/$file"
done
trap - ERR INT TERM
docker compose ps
echo "PASS: official v4.6.5 $rev, tagged source verified, proxy verified"
echo "Image rollback: $b/rollback.sh"
