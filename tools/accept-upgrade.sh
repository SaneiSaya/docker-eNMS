#!/usr/bin/env bash
# Run from the Compose project. Usage: bash accept.sh FULL_SHA [target-hostname]
# No writes to app data. Exit 0 checks passed, 2 awaiting run evidence, 1 failure.
set -Eeuo pipefail
[[ ${1:-} =~ ^[0-9a-f]{40}$ ]] || { echo 'Supply the expected full Git SHA'; exit 1; }
rev=$1
target=${2:-}
for svc in enms enms-scheduler redis scheduler-db; do
    id=$(docker compose ps -q "$svc")
    [[ -n $id && $(docker inspect -f '{{.State.Health.Status}}' "$id") == healthy ]] || { echo "FAIL $svc health"; exit 1; }
    if [[ $svc == enms* ]]; then
        [[ $(docker inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$id") == "$rev" ]] || { echo "FAIL $svc revision"; exit 1; }
        if [[ $svc == enms ]]; then app=$id; fi
    fi
    echo "PASS $svc"
done
started=$(docker inspect -f '{{.State.StartedAt}}' "$app")
if [[ -n $target ]]; then
    docker exec -w /eNMS/files/playbooks "$app" ansible-playbook --syntax-check -i localhost, linux_health_check.yml
fi
if [[ ${ENMS_CHECK_PROXY:-0} == 1 ]]; then
    ports=$(docker port "$app")
    [[ -z $ports ]] || { echo "FAIL published application ports"; exit 1; }
    origin=$(docker exec "$app" printenv SERVER_URL)
    [[ $origin =~ ^https://[a-zA-Z0-9.-]+(:443)?/?$ ]] || { echo "FAIL HTTPS origin"; exit 1; }
    for path in js/automation.js lib/jquery/jquery.min.js lib/bootstrap-select/bootstrap-select.min.{js,css}; do
        expected=$(docker exec "$app" cat "/eNMS/eNMS/static/$path" | sha256sum)
        actual=$(curl --noproxy '*' -kfsS --max-time 12 --connect-to ::127.0.0.1:443 "${origin%/}/static/$path" | sha256sum)
        [[ $actual == "$expected" ]] || { echo "FAIL proxy $path"; exit 1; }
        echo "PASS proxy $path (local routing only, TLS trust untested)"
    done
fi
docker exec -i "$app" python - "$started" "$target" <<'PY'
import os, sys
from datetime import datetime
from pathlib import Path
from urllib.request import urlopen
from sqlalchemy import create_engine, text

def require(ok, label):
    print(("PASS " if ok else "FAIL ") + label, flush=True)
    if not ok:
        raise SystemExit(1)

def probe():
    with urlopen("http://127.0.0.1:5000/login", timeout=8) as r:
        require(r.status == 200 and b'username' in r.read(), "login page")
    with urlopen(os.environ["SCHEDULER_ADDR"].rstrip("/") + "/healthz", timeout=8) as r:
        require(r.status == 200, "scheduler reachable from application")
    root = Path("/eNMS/eNMS/static/lib")
    for path, version in [("jquery/jquery.min.js", b"jQuery v3.6.4"),
                          ("bootstrap-select/bootstrap-select.min.js", b"v1.13.18"),
                          ("bootstrap-select/bootstrap-select.min.css", b"v1.13.18")]:
        require(version in (root / path).read_bytes()[:512], path)
    target = sys.argv[2]
    since = str(datetime.fromisoformat(sys.argv[1].replace("Z", "+00:00")).astimezone().replace(tzinfo=None))
    with create_engine(os.environ["DATABASE_URL"]).connect() as db:
        require(db.execute(text("SELECT 1")).scalar() == 1, "application database")
        if not target:
            print("SKIP health-check evidence (no target supplied)")
            return
        require(Path("/eNMS/files/playbooks/linux_health_check.yml").is_file(), "health playbook")
        pending = False
        for scheduled in (False, True):
            label = "scheduled" if scheduled else "manual"
            clause = "IS NOT NULL" if scheduled else "IS NULL"
            row = db.execute(text(f"""
                SELECT r.status,r.success,r.runtime,p.content,r.id,s.id
                FROM run r JOIN service s ON s.id=r.service_id
                LEFT JOIN service_report p ON p.service_id=s.id AND p.runtime=r.runtime
                WHERE s.name=:name AND r.runtime>=:since AND r.task_id {clause}
                ORDER BY r.runtime DESC LIMIT 1
            """), {"name":"Linux - Health Check","since":since}).first()
            if not row or row[0] == "Running":
                print("PENDING", label, "health check since startup")
                pending = True
                continue
            require(row[0] == "Completed" and row[1], label + " run " + row[2])
            html = row[3] or ""
            require(all(v in html for v in [target, "Standard Health Check Report", "Host health",
                "Individual task results", "Validate named credential", "Open eNMS results", f"/view_service_results/{row[4]}/{row[5]}"]),
                label + " stored health report for " + target)
        if pending:
            raise SystemExit(2)

try:
    probe()
except Exception as exc:
    sys.exit("FAIL application probe " + type(exc).__name__)
PY
[[ $(docker compose ps -q enms) == "$app" ]] || exit 1
echo "PASS selected deployment checks $rev"
