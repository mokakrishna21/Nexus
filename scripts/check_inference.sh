#!/usr/bin/env bash
# Exercise the same image as Railway with no network access at runtime.
set -euo pipefail
image="nexus-local-test-$$"
docker build --progress=plain -f Dockerfile.railway -t "$image" .
volume=$(docker volume create)
container=""
cleanup() {
  if [ -n "$container" ]; then docker rm -f "$container" >/dev/null; fi
  docker volume rm "$volume" >/dev/null
}
trap cleanup EXIT
export NEXUS_DATA_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32)+"=")')"
export NEXUS_METRICS_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export NEXUS_CLIENT_KEYS="$(python3 -c 'import secrets,json; print(json.dumps({"ci":secrets.token_urlsafe(32)}))')"
start() {
  container=$(docker run -d --network none --cpus 1 --memory 480m --memory-swap 480m \
    --read-only --tmpfs /tmp --security-opt no-new-privileges \
    -v "$volume:/var/lib/nexus" -e NEXUS_DATA_KEY -e NEXUS_CLIENT_KEYS -e NEXUS_METRICS_KEY \
    -e PORT=9000 "$@" "$image")
  for attempt in {1..60}; do
    if docker exec "$container" python -c "from urllib.request import urlopen; urlopen('http://127.0.0.1:9000/ready', timeout=2)" 2>/dev/null; then
      return
    fi
    if [ "$(docker inspect -f '{{.State.Running}}' "$container")" != true ]; then break; fi
    sleep 1
  done
  docker logs "$container"
  exit 1
}
start
docker exec -i "$container" python - first < scripts/probe_inference.py
docker stop -t 60 "$container" >/dev/null
docker rm "$container" >/dev/null
container=""
start
docker exec -i "$container" python - replay < scripts/probe_inference.py
