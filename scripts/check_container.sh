#!/usr/bin/env bash
# Build and start the real image without a provider credential or external runtime network.
set -euo pipefail
image=nexus-ci
docker build -t "$image" .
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
export NEXUS_MODELS="$(sed -n 's/^NEXUS_MODELS=//p' .env.example)"
container=$(docker run -d --read-only --network none --cap-drop ALL --tmpfs /tmp \
    -v "$volume:/var/lib/nexus" -e OPENAI_API_KEY=ci-only -e NEXUS_DATA_KEY -e NEXUS_CLIENT_KEYS \
    -e NEXUS_METRICS_KEY -e NEXUS_MODELS -e NEXUS_DAILY_MICROS=1000000 "$image")
for attempt in {1..30}; do
  if docker exec "$container" python -c "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/ready',timeout=3)" 2>/dev/null; then
    docker exec -i "$container" python - <<'PY'
import json, os
from urllib.request import Request, urlopen
assert os.getuid() == 10001
token = json.loads(os.environ['NEXUS_CLIENT_KEYS'])['ci']
body = {"model":"nexus-auto","messages":[{"role":"user","content":"Hello"}]}
request = Request('http://127.0.0.1:8000/v1/routing/predict', json.dumps(body).encode(),
                  {'Content-Type':'application/json','Authorization':'Bearer '+token})
with urlopen(request,timeout=5) as response:
    assert json.load(response)['alias'] == 'fast'
PY
    exit 0
  fi
  sleep 1
done
docker logs "$container"
exit 1
