#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
cd /opt/docker/docker-enms
[[ $EUID == 0 && $(hostname -s) == "${1:?Expected hostname}" ]]
exec 9>/run/enms-release.lock
flock -n 9
rev=3ba02fb3885a3a7c0502c9a6c25d4c767138a59e
git cat-file -e "$rev^{commit}"
read -rp 'Paste the HTTPS origin from your eNMS address bar (https://IP or https://name, port 443): ' url </dev/tty
url=${url%/}
python3 - "$url" <<'PY'
import re,sys
from urllib.parse import urlsplit
s=sys.argv[1]
u=urlsplit(s)
assert re.fullmatch(r'https://[A-Za-z0-9.-]+(:[0-9]+)?',s)
assert u.hostname not in ('localhost','127.0.0.1','0.0.0.0') and u.port in (None,443)
PY
unset SERVER_URL COMPOSE_FILE COMPOSE_PROFILES
id=$(docker compose ps -q enms)
test "$(docker inspect -f '{{.Config.Image}}' "$id")" = enms-local:4.6.5
test "$(docker inspect -f '{{.Image}}' "$id")" = "$(docker image inspect -f '{{.Id}}' enms-local:4.6.5)"
test "$(docker inspect -f '{{.State.Health.Status}}' "$id")" = healthy
docker exec nginx-nginx-1 nginx -t
docker exec "$id" test -s /var/lib/enms/sqlite/application.db
b=$(mktemp -d /root/enms-pr62.XXXXXXXX)
echo "Backup: $b"
proxy=deploy/compose.reverse-proxy.yml
release=deploy/compose.release.yml
cp -p .env "$proxy" "$release" "$b/"
docker compose config --format json >"$b/before.json"
mkdir "$b/image"
git show "$rev:eNMS/static/js/automation.js" >"$b/image/automation.js"
git show "$rev:$proxy" >"$b/proxy.new"
chmod 644 "$b/image/automation.js"
cat >"$b/image/Dockerfile" <<'EOF'
FROM enms-local:4.6.5
COPY automation.js /eNMS/eNMS/static/js/automation.js
EOF
image=enms-local:pr62-3ba02fb
docker build --pull=false -t "$image" "$b/image"
printf '#!/usr/bin/env bash\nset -eu\ncd /opt/docker/docker-enms\nb=%q\n' "$b" >"$b/rollback.sh"
cat >>"$b/rollback.sh" <<'EOF'
unset SERVER_URL COMPOSE_FILE COMPOSE_PROFILES
cp -p "$b/.env" .env
cp -p "$b/compose.release.yml" "$b/compose.reverse-proxy.yml" deploy/
if [[ ${1:-} != config-only ]]; then
    docker compose up -d --no-deps --no-build --pull never --force-recreate --wait --wait-timeout 180 enms
    docker exec nginx-nginx-1 nginx -t
    docker exec nginx-nginx-1 nginx -s reload
fi
EOF
chmod 700 "$b/rollback.sh"
echo "Rollback: $b/rollback.sh"
mode=config-only
trap 'trap - ERR INT TERM; echo "Restoring prior configuration"; bash "$b/rollback.sh" "$mode"; exit 1' ERR INT TERM
sed -i '/^[[:space:]]*SERVER_URL=/d' .env
printf '\nSERVER_URL=%s\n' "$url" >>.env
cp "$b/proxy.new" "$proxy"
sed -i "s|image: enms-local:4.6.5$|image: $image|" "$release"
docker compose config --format json >"$b/after.json"
python3 - "$b" "$url" "$image" <<'PY'
import json,sys,pathlib
before,after=[json.loads((pathlib.Path(sys.argv[1])/p).read_text()) for p in ('before.json','after.json')]
app=after['services']['enms']
assert app['image']==sys.argv[3] and not app.get('ports')
assert app['environment']['SERVER_URL']==sys.argv[2]
assert app['environment']['DATABASE_URL']=='sqlite:////var/lib/enms/sqlite/application.db'
assert 'reverse-proxy' in app['networks']
for cfg in (before,after):
    a=cfg['services']['enms']
    a.pop('ports',None)
    a.pop('image')
    a['environment'].pop('SERVER_URL')
assert before==after, 'Unexpected Compose changes'
PY
mode=full
docker compose up -d --no-deps --no-build --pull never --force-recreate --wait --wait-timeout 180 enms
new=$(docker compose ps -q enms)
test "$(docker inspect -f '{{.Image}}' "$new")" = "$(docker image inspect -f '{{.Id}}' "$image")"
test -z "$(docker port "$new")"
test "$(docker exec "$new" printenv SERVER_URL)" = "$url"
docker exec "$new" cat /eNMS/eNMS/static/js/automation.js | cmp - "$b/image/automation.js"
docker exec nginx-nginx-1 nginx -t
docker exec nginx-nginx-1 nginx -s reload
sleep 2
curl --noproxy '*' -kfsS --retry 3 --retry-all-errors --max-time 12 --connect-to ::127.0.0.1:443 "$url/static/js/automation.js" -o "$b/served.js"
cmp "$b/served.js" "$b/image/automation.js"
trap - ERR INT TERM
docker compose ps
echo "PASS: proxy served PR 62 JavaScript, no host port, SERVER_URL=$url"
echo "Rollback: $b/rollback.sh"
