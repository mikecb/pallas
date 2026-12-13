#!/usr/bin/env bash
# The four-service test (issue 55): Pallas, Nomos, Horae and Aletheia run
# together, each signs in to the others as a client of one throwaway OpenID
# Connect issuer, every feed is checked under the convention, and every reader
# is run against the real publisher.
#
#   ROOT=/path/with/pallas,nomos,horae,aletheia PGURL=postgresql://user:pw@localhost \
#     platform/run.sh
#
# Each checkout must be installed already (.venv in each: uv sync for Pallas,
# Nomos and Aletheia; pip install -e '.[dev]' -e kit for Horae). PGURL is a
# server where the user may create databases; pgvector must be installed.
set -euo pipefail
ROOT=${ROOT:?set ROOT to the directory holding the four checkouts}
PGURL=${PGURL:?set PGURL, e.g. postgresql://postgres:postgres@localhost}
WORK=$(mktemp -d)
P=$ROOT/pallas/.venv/bin N=$ROOT/nomos/.venv/bin H=$ROOT/horae/.venv/bin A=$ROOT/aletheia/.venv/bin
PIDS=()
cleanup() {
  status=$?
  for pid in "${PIDS[@]}"; do kill "$pid" 2>/dev/null || true; done
  if [ $status -ne 0 ]; then
    for log in "$WORK"/*.log; do echo "--- $log"; tail -n 40 "$log"; done
  fi
  exit $status
}
trap cleanup EXIT
step() { echo; echo "== $*"; }
wait_for() {  # url
  for _ in $(seq 60); do curl -s -o /dev/null "$1" && return 0; sleep 1; done
  echo "$1 did not come up"; return 1
}
expect() {  # pattern file: fail unless the reader's output says what the publisher holds
  grep -Eq "$1" "$2" || { echo "expected /$1/ in:"; cat "$2"; return 1; }
}

step "databases"
for db in pallas nomos aletheia; do
  psql "$PGURL/postgres" -qc "DROP DATABASE IF EXISTS e2e_$db" -c "CREATE DATABASE e2e_$db"
done

step "issuer"
"$P/python" "$ROOT/pallas/platform/issuer.py" --port 9000 \
  pallas=s-pallas nomos=s-nomos aletheia=s-aletheia horae=s-horae >"$WORK/issuer.log" 2>&1 &
PIDS+=($!)
wait_for http://localhost:9000/.well-known/openid-configuration

ISSUER=http://localhost:9000
export PALLAS_DATABASE_URL=$PGURL/e2e_pallas PALLAS_OIDC_ISSUER=$ISSUER PALLAS_OIDC_AUDIENCE=pallas \
  PALLAS_OIDC_CLIENT_ID=pallas-web PALLAS_OIDC_CLIENT_SECRET=unused \
  PALLAS_SESSION_SECRET=e2e-only-not-a-secret-at-all-000000 \
  PALLAS_NOMOS_URL=http://localhost:8480 PALLAS_NOMOS_CLIENT_ID=pallas PALLAS_NOMOS_CLIENT_SECRET=s-pallas
export NOMOS_DATABASE_URL=$PGURL/e2e_nomos NOMOS_ISSUER=$ISSUER NOMOS_AUDIENCE=nomos \
  NOMOS_SESSION_SECRET=e2e-only-not-a-secret-at-all-000000 \
  NOMOS_FEED_READERS="aletheia=catalog,findings,control-results,inventory-changes;pallas=catalog,control-results,inventory-changes;horae=inventory-changes" \
  NOMOS_PALLAS_CLIENT_ID=nomos NOMOS_PALLAS_CLIENT_SECRET=s-nomos \
  NOMOS_HORAE_CLIENT_ID=nomos NOMOS_HORAE_CLIENT_SECRET=s-nomos
export ALETHEIA_DATABASE_URL=$PGURL/e2e_aletheia ALETHEIA_OIDC_ISSUER=$ISSUER ALETHEIA_OIDC_AUDIENCE=aletheia \
  ALETHEIA_NOMOS_CLIENT_ID=aletheia ALETHEIA_NOMOS_CLIENT_SECRET=s-aletheia \
  ALETHEIA_HORAE_CLIENT_ID=aletheia ALETHEIA_HORAE_CLIENT_SECRET=s-aletheia \
  ALETHEIA_PALLAS_CLIENT_ID=aletheia ALETHEIA_PALLAS_CLIENT_SECRET=s-aletheia \
  ALETHEIA_OIDC_CLIENT_ID=aletheia-web ALETHEIA_OIDC_CLIENT_SECRET=unused \
  ALETHEIA_SESSION_SECRET=e2e-only-not-a-secret-at-all-000000 ALETHEIA_PUBLIC_URL=http://localhost:8380

step "Pallas: schema, first member, feed grants, the tiers confirmed"
GOV=governance@example.test
"$P/pallas" init-db
"$P/pallas" bootstrap --as $GOV --governance $GOV >/dev/null
for feed in criticality-tiers expected-controls acknowledgements third-parties; do
  "$P/pallas" grant-role --as $GOV --to client:nomos --role reader:$feed --rationale "e2e" >/dev/null
done
for feed in criticality-tiers expected-controls third-parties; do
  "$P/pallas" grant-role --as $GOV --to client:aletheia --role reader:$feed --rationale "e2e" >/dev/null
done
"$P/pallas" set-tiers --as $GOV --starting --rationale "e2e" >/dev/null
"$P/pallas" web --port 8080 >"$WORK/pallas.log" 2>&1 &
PIDS+=($!)

step "Nomos: schema, and a system confirmed by its owner signed in at the issuer"
"$N/nomos" init-db
SYS=$("$N/python" "$ROOT/pallas/platform/seed_nomos.py" $ISSUER)
echo "system $SYS"
"$N/nomos" serve --port 8480 >"$WORK/nomos.log" 2>&1 &
PIDS+=($!)

step "Horae"
mkdir -p "$WORK/horae"
HORAE_DATA_DIR=$WORK/horae HORAE_HOST=127.0.0.1 HORAE_PORT=8750 \
  HORAE_SYSLOG_UDP_PORT=0 HORAE_SYSLOG_TCP_PORT=0 HORAE_TOKENS=owner:e2e-horae-owner \
  HORAE_OIDC_ISSUER=$ISSUER HORAE_FEED_READERS="aletheia=readings,anomalies;nomos=anomalies" \
  HORAE_NOMOS_SYSTEM=sys_e2e "$H/horae" serve >"$WORK/horae.log" 2>&1 &
PIDS+=($!)

step "Aletheia"
"$A/aletheia" init-db
RISK=risk@example.test
"$A/aletheia" bootstrap --company "E2E" --owner $RISK >/dev/null
"$A/aletheia" grant-role --as $RISK --to $RISK --role risk_function >/dev/null
# Pallas and Nomos read the risk feed; only Pallas sees the money figures.
for grant in "pallas risk" "pallas risk-figures" "nomos risk"; do
  set -- $grant
  "$A/aletheia" grant-feed --as $RISK --client $1 --feed $2 >/dev/null
done
"$A/aletheia" web --port 8380 >"$WORK/aletheia.log" 2>&1 &
PIDS+=($!)

wait_for http://localhost:8080/
wait_for http://localhost:8480/
wait_for http://localhost:8750/v1/health
wait_for http://localhost:8380/login

step "Pallas reads Nomos, and a control comes to be expected of the system"
"$P/pallas" sync-catalog --as $GOV >"$WORK/out"
expect "\"$SYS\"" "$WORK/out"
"$P/pallas" sync-results >"$WORK/out"
expect '"cursor"' "$WORK/out"
"$P/pallas" sync-connections >"$WORK/out"
expect '"read"' "$WORK/out"
"$P/python" "$ROOT/pallas/platform/seed_pallas.py" $GOV
"$P/pallas" expected "$SYS" >"$WORK/out"
expect '"count": 1,' "$WORK/out"

step "Aletheia reads the catalog and Pallas, and publishes the risk feed"
"$A/aletheia" ingest feed --url http://localhost:8480 --source nomos --feed catalog --kind catalog \
  --client-env ALETHEIA_NOMOS >"$WORK/out"
expect "\"$SYS\"" "$WORK/out"
for feed in expected-controls criticality-tiers third-parties; do
  "$A/aletheia" ingest feed --url http://localhost:8080 --source pallas --feed $feed --kind $feed \
    --client-env ALETHEIA_PALLAS >"$WORK/out"
  echo "pallas $feed: read"
  expect '"read": "snapshot"' "$WORK/out"
done
"$A/aletheia" publish-feeds >"$WORK/out"
# One record for the system and one for the control expected of it.
expect '"published": 2' "$WORK/out"

step "Pallas reads what Aletheia says is at stake"
PALLAS_ALETHEIA_URL=http://localhost:8380 "$P/pallas" sync-risk >"$WORK/out"
expect '"new": 2' "$WORK/out"

step "every feed, as its readers see it"
"$P/python" "$ROOT/pallas/platform/check.py"

step "Nomos reads Pallas"
"$N/nomos" collect pallas --url http://localhost:8080 | tee "$WORK/out"
expect '^criticality-tiers: 3 records; 21 facts new' "$WORK/out"
expect '^expected-controls: 1 records; [1-9]' "$WORK/out"

step "Nomos reads Horae"
"$N/nomos" collect horae home --url http://localhost:8750 | tee "$WORK/out"
expect '^horae:home: 0 open anomalies' "$WORK/out"

step "Horae reads Nomos (the horae-nomos connector)"
HORAE_URL=http://localhost:8750 HORAE_TOKEN=e2e-horae-owner NOMOS_URL=http://localhost:8480 \
  NOMOS_OIDC_ISSUER=$ISSUER NOMOS_CLIENT_ID=horae NOMOS_CLIENT_SECRET=s-horae \
  HORAE_NOMOS_STATE=$WORK/horae-nomos.json "$H/horae-nomos" --once 2>/dev/null | tee "$WORK/out"
expect '"read": "snapshot", "sent": [1-9]' "$WORK/out"

step "Aletheia reads Nomos and Horae"
for spec in "8480 nomos findings ALETHEIA_NOMOS" "8480 nomos control-results ALETHEIA_NOMOS" \
  "8480 nomos inventory-changes ALETHEIA_NOMOS" "8750 horae readings ALETHEIA_HORAE" \
  "8750 horae anomalies ALETHEIA_HORAE"; do
  set -- $spec
  "$A/aletheia" ingest feed --url http://localhost:$1 --source $2 --feed $3 --kind $3 \
    --client-env $4 >"$WORK/out"
  echo "$2 $3: read"
  expect '"read": "snapshot"' "$WORK/out"
done
# The system Nomos confirmed reached Aletheia as a signal.
"$A/aletheia" ingest feed --url http://localhost:8480 --source nomos-again --feed inventory-changes \
  --kind inventory-changes --client-env ALETHEIA_NOMOS >"$WORK/out"
expect '"new": [1-9]' "$WORK/out"
# What Horae holds of its readings is what Aletheia read up to.
held=$(curl -s -H "Authorization: Bearer $(curl -s -d 'grant_type=client_credentials&client_id=aletheia&client_secret=s-aletheia' $ISSUER/token | "$P/python" -c 'import json,sys;print(json.load(sys.stdin)["access_token"])')" \
  http://localhost:8750/feeds/v1/readings/snapshot | tail -n 1 | "$P/python" -c 'import json,sys;print(json.load(sys.stdin)["cursor"])')
"$A/aletheia" ingest feed --url http://localhost:8750 --source horae --feed readings --kind readings \
  --client-env ALETHEIA_HORAE >"$WORK/out"
expect "\"cursor\": \"$held\"" "$WORK/out"

echo
echo "All four services read one another."
