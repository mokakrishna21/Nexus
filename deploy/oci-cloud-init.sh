#!/bin/bash
# First boot only, on a dedicated Ubuntu 24.04 VM. Do not put secrets in user data.
set -euo pipefail
umask 077
export DEBIAN_FRONTEND=noninteractive
revision=3ef3a95908d64f946341b13eb7d5d97b3d852398
test ! -e /opt/nexus
apt-get -o Acquire::Retries=3 update
apt-get -o Acquire::Retries=3 install -y --no-install-recommends ca-certificates git python3 docker.io docker-compose-v2
systemctl enable --now docker
install -d -m 700 /opt/nexus
cd /opt/nexus
git init -q
git remote add origin https://github.com/mokakrishna21/Nexus.git
git fetch --depth 1 origin "$revision"
git checkout --detach FETCH_HEAD
test "$(git rev-parse HEAD)" = "$revision"
python3 scripts/init_local.py
export COMPOSE_FILE=compose.self-hosted.yaml
docker compose up -d --build --wait --wait-timeout 120
docker compose exec -T nexus python - <<'PY'
import json, os, uuid
import httpx

token = json.loads(os.environ["NEXUS_CLIENT_KEYS"])["app"]
headers = {"Authorization": "Bearer " + token, "x-nexus-request-id": uuid.uuid4().hex}
body = {"model": "nexus-auto", "max_completion_tokens": 32,
        "messages": [{"role": "user", "content": "What is the capital of France?"}]}
with httpx.Client(base_url="http://127.0.0.1:8000", trust_env=False, timeout=60) as client:
    client.get("/ready").raise_for_status()
    response = client.post("/v1/chat/completions", headers=headers, json=body)
    result = response.raise_for_status().json()
    if "paris" not in result["choices"][0]["message"]["content"].lower():
        raise SystemExit("Unexpected model response")
    replay = client.post("/v1/chat/completions", headers=headers, json=body)
    if replay.headers.get("x-nexus-replayed") != "true" or replay.json() != result:
        raise SystemExit("Replay failed")
    print("Nexus verified", result["model"], result["usage"]["total_tokens"],
          response.headers["x-nexus-trace-id"])
PY
