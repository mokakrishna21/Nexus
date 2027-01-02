"""Run inside a disposable, network-isolated Nexus container."""

import hashlib
import json
import os
import sys
from pathlib import Path

import httpx

replay = sys.argv[1] == "replay"
record = Path("/var/lib/nexus/check.sha256")
client_key = json.loads(os.environ["NEXUS_CLIENT_KEYS"])["ci"]
headers = {"Authorization": "Bearer " + client_key, "x-nexus-request-id": "smoke"}
metrics = {"Authorization": "Bearer " + os.environ["NEXUS_METRICS_KEY"]}
body = {
    "model": "nexus-auto",
    "max_completion_tokens": 32,
    "messages": [{"role": "user", "content": "What is the capital of France?"}],
}

with httpx.Client(
    base_url="http://127.0.0.1:9000", timeout=60, trust_env=False
) as client:
    assert client.get("/v1/models").status_code == 401
    assert client.get("/metrics", headers=headers).status_code == 401
    if not replay:
        route = client.post("/v1/routing/predict", json=body, headers=headers)
        assert route.raise_for_status().json()["alias"] == "local"
    result = client.post("/v1/chat/completions", json=body, headers=headers)
    assert result.status_code == 200, result.text
    assert (result.headers.get("x-nexus-replayed") == "true") == replay
    assert int(result.headers["x-nexus-trace-id"], 16)
    response = result.json()
    answer = response["choices"][0]["message"]["content"]
    assert "paris" in answer.lower(), repr(answer)
    usage = response["usage"]
    assert usage["prompt_tokens"] > 0 and 0 < usage["completion_tokens"] <= 32
    total = usage["prompt_tokens"] + usage["completion_tokens"]
    assert total == usage["total_tokens"] == response["nexus"]["charged_micros"]
    digest = hashlib.sha256(json.dumps(response, sort_keys=True).encode()).hexdigest()
    stats = client.get("/metrics", headers=metrics).raise_for_status().text
    assert 'nexus_daily_calls{state="done"} 1.0' in stats
    assert f'nexus_daily_micros{{state="done"}} {total}.0' in stats
    if replay:
        assert digest == record.read_text()
        assert "nexus_provider_seconds_count{" not in stats
        print(
            "Verified identical replay after container replacement, no new inference."
        )
    else:
        record.write_text(digest)
        assert 'nexus_provider_seconds_count{alias="local"} 1.0' in stats
        print("Model", response["model"], "answer", repr(answer), "usage", usage)
        print("Trace", result.headers["x-nexus-trace-id"], "elapsed", result.elapsed)
    peak = Path("/sys/fs/cgroup/memory.peak")
    if peak.exists():
        print("Peak container memory in bytes", peak.read_text().strip())
