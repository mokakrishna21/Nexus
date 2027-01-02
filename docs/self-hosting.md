# Self-hosted inference on Docker or Railway

This profile runs [SmolLM2-135M-Instruct](https://huggingface.co/HuggingFaceTB/SmolLM2-135M-Instruct) with [llama.cpp](https://github.com/ggml-org/llama.cpp) on CPU. It suits short prompts and occasional requests. A model this small can give incorrect answers even to simple questions. Evaluate representative examples before relying on its output.

The [image](../Dockerfile.railway) downloads a [112 MB quantization](https://huggingface.co/bartowski/SmolLM2-135M-Instruct-GGUF) at build time and verifies its SHA-256. Nexus contacts the model over loopback. No external provider key is needed. For an external API use the [standard image](../Dockerfile) and [operator guide](operations.md).

## Verify the image

Run from the repository root with Linux containers, Docker, Bash and Python 3. The build needs network access. The test uses a disposable volume, random credentials, one CPU and 480 MiB with runtime networking disabled.

```bash
bash scripts/check_inference.sh
```

The [GitHub Actions check](../.github/workflows/inference.yml) runs the same command. It checks access controls, a routing preview, an actual completion, reported tokens, a trace ID and Prometheus counters. It replaces the container and checks the identical reply without another inference call. This smoke test establishes interoperability. It gives no accuracy or throughput guarantee.

## Use your own computer or VM

Run these commands once from a fresh checkout on a trusted host with Docker Compose and Python 3.

```bash
python3 scripts/init_local.py
docker compose -f compose.self-hosted.yaml up -d --build --wait
curl -fsS http://127.0.0.1:8000/ready
```

The [initializer](../scripts/init_local.py) creates a private `.env.self-hosted` and refuses to replace existing keys. Back it up separately from the named volume. Reuse it on upgrades. The [Compose service](../compose.self-hosted.yaml) binds only to loopback. Enter it with `docker compose -f compose.self-hosted.yaml exec nexus sh` to run the authenticated check below. For remote administration, use an SSH tunnel. Keep the host online while serving requests.

To stop the service while preserving the ledger, run `docker compose -f compose.self-hosted.yaml down` without the volume removal flag.

## Oracle Cloud Always Free

Use a dedicated Ubuntu 24.04 VM. Before launch, check the [current free allowance](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm), existing usage and home-region capacity. Select an Always Free eligible Ampere A1 Flex instance with 1 OCPU, 4 GB RAM and a 50 GB boot volume only if they fit the remaining allowance. Confirm a zero charge for the full configuration. Idle instances may be reclaimed, so keep independent backups.

1. Restrict SSH to your own source address or use a private administration path. Provide an SSH public key. Keep 8000 and 8081 closed to public ingress. The build needs outbound access to package, container and model registries.
2. Review the [first-boot script](../deploy/oci-cloud-init.sh) and supply it as cloud-init user data on a **new** instance. It pins a tested Git revision, installs Docker, starts the Compose service and verifies a completion and replay. It generates credentials on the VM. Never include private keys or application tokens in user data.
3. On the VM, run `sudo cloud-init status --wait`, check for `Nexus verified` in `/var/log/cloud-init-output.log`, then run `curl -fsS http://127.0.0.1:8000/ready`. The first boot can take several minutes. Check the log before retrying a failed initialization.
4. Keep a private backup of `/opt/nexus/.env.self-hosted` separate from the ledger backup. Use `ssh -N -L 8000:127.0.0.1:8000 ubuntu@HOST` from an authorized machine to reach the service locally. The client token is the value of `app` in `NEXUS_CLIENT_KEYS`. Keep the other two keys on the server and in secure backups.

For upgrades, use a root shell in `/opt/nexus`, fetch and check out a reviewed revision and run `docker compose -f compose.self-hosted.yaml up -d --build --wait`. Retain the credentials and volume. Repeat the authenticated check after each deployment.

## Deploy one Railway service

1. Confirm the workspace is on [Free or Trial](https://docs.railway.com/pricing/free-plan) and has credit available. Services can sleep, incur cold starts and stop when credits run out. Avoid paid upgrades and automatic top-ups for a zero-spend deployment.
2. Create an empty service, attach a [volume](https://docs.railway.com/volumes) at `/var/lib/nexus` and use one replica. The launcher checks for a mount before startup. It prepares a private ledger directory as root, then starts the gateway and model as separate unprivileged users.
3. Set the three private service variables below. Generate them once in a private terminal. Keep an independent encrypted backup of the data key. Never commit these values or paste them into tickets or CI logs.
4. Connect the GitHub repository at its root and select the reviewed branch. [railway.toml](../railway.toml) selects the Dockerfile and probes `/ready`. Use the platform's `PORT` or set it to `8000`. Reserve 8081 for the model. Leave the start command unset.
5. Wait for a healthy deployment. Keep traffic private until the authenticated check below passes. For external clients use a trusted TLS endpoint with ingress limits. Expose only the gateway, restrict probes and metrics, and keep prompt bodies and credentials out of logs.

```bash
python3 - <<'PY'
import json, secrets
print("NEXUS_DATA_KEY=" + secrets.token_urlsafe(32) + "=")
print("NEXUS_METRICS_KEY=" + secrets.token_urlsafe(32))
print("NEXUS_CLIENT_KEYS=" + json.dumps({"app": secrets.token_urlsafe(32)}))
PY
```

## Check the deployed service

From a private shell inside the service, send one short request. This consumes local quota and hosting resources. The command prints only the response text, token counts and trace ID.

```bash
python - <<'PY'
import json, os, uuid
import httpx
base = "http://127.0.0.1:" + os.getenv("PORT", "8000")
key = json.loads(os.environ["NEXUS_CLIENT_KEYS"])["app"]
with httpx.Client(base_url=base, trust_env=False, timeout=60) as client:
    client.get("/ready").raise_for_status()
    headers = {"Authorization": "Bearer " + key, "x-nexus-request-id": uuid.uuid4().hex}
    query = {"model": "nexus-auto", "max_completion_tokens": 32,
             "messages": [{"role": "user", "content": "What is the capital of France?"}]}
    result = client.post("/v1/chat/completions", json=query, headers=headers)
    answer = result.raise_for_status().json()
    print(answer["choices"][0]["message"]["content"], answer["usage"],
          result.headers["x-nexus-trace-id"])
PY
```

## Operating limits

- One in-flight completion, a 1,024-token context and up to 64 output tokens. Nexus estimates input size conservatively. Shorten requests that exceed the context limit.
- The local alias uses **one quota unit per token**. The standard API's `*_micros` fields and metrics represent these units in this profile. `NEXUS_DAILY_MICROS` defaults to 10,000 units per client and `NEXUS_RPM` to six dispatches per minute. Check Railway for actual hosting cost and credits.
- Monitor disk usage and back up SQLite and the key separately. The ledger lives in `/var/lib/nexus/ledger/gateway.sqlite3`. For rollback, redeploy the last known good compatible image with the same mount and variables. Check readiness and replay before restoring traffic. A single volume can mean downtime during redeploys.
