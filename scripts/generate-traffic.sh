#!/usr/bin/env bash
# Sends a burst of realistic traffic through the frontend so there is fresh
# telemetry (traces, logs, errors, slow queries) to look at in Datadog.
#
# Usage: scripts/generate-traffic.sh [rounds]            (default 10)
# Env:   KUBE_CONTEXT (default 2-scn-sandbox-cluster), NAMESPACE (default demo), LOCAL_PORT (default 18090)
set -u

ROUNDS="${1:-10}"
CTX="${KUBE_CONTEXT:-2-scn-sandbox-cluster}"
NS="${NAMESPACE:-demo}"
PORT="${LOCAL_PORT:-18090}"
BASE="http://localhost:$PORT"

kubectl --context "$CTX" -n "$NS" port-forward svc/frontend "$PORT:80" >/dev/null 2>&1 &
PF=$!
trap 'kill $PF 2>/dev/null' EXIT
for _ in $(seq 1 20); do curl -s -o /dev/null "$BASE/healthz" && break; sleep 0.5; done
curl -s -o /dev/null "$BASE/healthz" || { echo "could not reach the frontend (check AWS login / kube context)"; exit 1; }

req() {  # method path [json-body] -> prints "status"
  local m="$1" p="$2" b="${3:-}"
  if [ -n "$b" ]; then
    curl -s -o /tmp/tb.out -w '%{http_code}' -X "$m" -H 'Content-Type: application/json' -d "$b" "$BASE$p"
  else
    curl -s -o /tmp/tb.out -w '%{http_code}' -X "$m" "$BASE$p"
  fi
}

TITLES=("write docs" "fix login bug" "review PR" "update dashboard" "rotate keys" "plan sprint" "clean up logs" "deploy hotfix")

for i in $(seq 1 "$ROUNDS"); do
  title="${TITLES[$((RANDOM % ${#TITLES[@]}))]} #$i"
  s1=$(req POST /api/tasks "{\"title\":\"$title\"}")
  id=$(sed -n 's/.*"id": *\([0-9]*\).*/\1/p' /tmp/tb.out)
  s2=$(req GET /api/tasks)
  s3=$(req GET /api/stats)
  s4=$(req PATCH "/api/tasks/$id" '{"done":true}')
  s5=$(req GET "/api/tasks?status=done")
  s6=$(req DELETE "/api/tasks/$id")
  extra=""
  case $((i % 5)) in
    1) extra="slow-query:$(req GET '/api/debug/slow-query?seconds=1.2')" ;;
    2) extra="error:$(req GET '/api/debug/error?rate=1')" ;;
    3) extra="cpu:$(req GET '/api/debug/cpu?n=30')" ;;
    4) extra="slow:$(req GET '/api/debug/slow?ms=800') bad-input:$(req POST /api/tasks '{}')" ;;
    0) extra="not-found:$(req GET /api/tasks/999999999)" ;;
  esac
  echo "round $i/$ROUNDS: create=$s1 list=$s2 stats=$s3 done=$s4 filter=$s5 delete=$s6  $extra"
done
echo "finished $ROUNDS rounds"
