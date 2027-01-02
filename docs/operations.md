# Operating the live gateway

Use the live service for authenticated, non-streaming text completions on **one host with persistent local disk**. It sends message content to the configured provider. The [offline gateway](gateway.md) and [benchmark](invoices.md) run separately and never consume provider credits.

| Interface | Access | Behavior |
| --- | --- | --- |
| `GET /health` | Local probe | Process liveness and mode |
| `GET /ready` | Local probe | Checks database access, schema and key. No provider request. |
| `GET /v1/models` | Client token | Lists configured aliases and `nexus-auto` |
| `POST /v1/routing/predict` | Client token | Evaluates a fresh call without reserving, dispatching or renewing a session |
| `POST /v1/chat/completions` | Client token | Reserves, dispatches once, settles and records a replayable result |
| `GET /metrics` | Separate metrics token | Prometheus text exposition |

## 1. Configure a host

Copy [the environment example](../.env.example) into a private file for local Compose. In a managed environment inject the same values from your secret store. Keep the gateway bound to loopback or a private service network. Put TLS, ingress rate limits, access controls and request-size limits at the edge. Allow only trusted operators to reach the probes and metrics. Disable capture of request bodies, authorization headers and query strings in proxies and instrumentation.

```bash
umask 077
cp -n .env.example .env
python3 -c 'import secrets; print(secrets.token_urlsafe(32) + "=")'
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

Generate these values in a private terminal. Use the first for `NEXUS_DATA_KEY`, the second for `NEXUS_METRICS_KEY`, and the third as the value of `demo` inside `NEXUS_CLIENT_KEYS`. Give each client a different token. Set `OPENAI_API_KEY` to a provider project key with appropriate limits. Never put the provider key into a gateway client.

| Setting | Meaning |
| --- | --- |
| `NEXUS_CLIENT_KEYS` | JSON object mapping stable client names to bearer tokens of 32–256 printable non-space ASCII characters. Keep names stable during token rotation. |
| `NEXUS_DATA_KEY` | URL-safe base64 encoding of 32 random bytes. Preserve across restarts. Losing the key prevents replay and startup on that database. |
| `NEXUS_METRICS_KEY` | Independent bearer token for the scraper. |
| `NEXUS_DB` | Local SQLite file. Compose mounts the named volume at `/var/lib/nexus`. For a host process, explicitly set an absolute file path on persistent disk. |
| `NEXUS_MODELS` | JSON map of aliases to provider model IDs, integer quality tiers, context limits and token rates. Reserve `nexus-auto`, `r0`, `r1` and `s1` for routing. |
| `NEXUS_DAILY_MICROS` | Per-client dispatch allowance per UTC day. The example uses 1,000,000 microdollars (USD 1). |
| `NEXUS_MAX_OUTPUT` | Maximum and default `max_completion_tokens`, 1,024 by default. |
| `NEXUS_TIMEOUT` | Provider deadline in seconds, default 45. Keep shutdown and upstream proxy timeouts longer. |
| `NEXUS_CONCURRENCY` | Per-process slots shared by routing and completions, default 8. |
| `NEXUS_RPM` | New provider dispatches per client in a rolling 60-second window, default 60. |
| `NEXUS_BASE_URL` | Defaults to `https://api.openai.com/v1`. Only use a trusted endpoint with a matching key. HTTP is accepted for loopback tests. |
| `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` | Optional OTLP/HTTP collector URL ending in `/v1/traces`. Keep the collector private. |

The example uses [GPT-4.1 mini](https://developers.openai.com/api/docs/models/gpt-4.1-mini) and [GPT-4.1](https://developers.openai.com/api/docs/models/gpt-4.1) with local context caps. Check access, model availability and your provider's current price schedule before sending traffic. A rate is an integer **microdollars per million tokens**. For example, USD 0.40 per million input tokens becomes `400000`. The adapter uses standard text token pricing. Account separately for discounts, taxes and additional fees.

## 2. Start the service

```bash
docker compose up -d --build
docker compose ps
curl -fsS http://127.0.0.1:8000/ready
```

The [container](../Dockerfile) runs as UID 10001 with a read-only root filesystem under [Compose](../compose.yaml). Use one worker per store. For a native install on Python 3.11 or later, export the settings in the process environment, activate a virtual environment and run the commands below. Uvicorn does not load the Compose file automatically.

```bash
export NEXUS_DB="$PWD/data/gateway.sqlite3"
python -m pip install -r requirements-live.lock
python -m uvicorn nexus_live:create_app --factory --host 127.0.0.1 --port 8000 \
  --no-access-log --no-proxy-headers --limit-concurrency 128 --timeout-graceful-shutdown 60
```

## 3. Verify routing before spending

Set `NEXUS_CLIENT_TOKEN` to the gateway token for the test client in a separate shell. The [smoke check](../scripts/smoke.py) uses loopback, disables redirects, and prints only the alias and amount by default.

```bash
python3 scripts/smoke.py
```

To send one billable text request capped at 32 output tokens, explicitly run `python3 scripts/smoke.py --send`. A preview cannot validate the provider key, model access or actual billing. Compare the first settled request with the provider's usage record.

The API accepts `model`, `messages`, optional `max_completion_tokens` and optional `stream: false`. The JSON body is limited to 256 KiB and 128 text messages. Tools, media, streaming and client-selected provider URLs are unsupported. Use `Authorization: Bearer <client token>`. Send the required chat history with each call.

| Header | Behavior |
| --- | --- |
| `x-nexus-request-id` | Generate a unique, opaque ID **before** dispatch. Retain it for retries. If omitted the server generates an ID, which may be unavailable after a lost response. |
| `x-nexus-session-id` | Optional. Enables a routing session. A successful new completion extends it for 15 minutes. |
| `x-nexus-policy` | For `nexus-auto`, choose `s1` to keep the first selected model or `r1` to rank each call. The default is `s1` with a session and `r1` otherwise. Fixed aliases omit this header. |

IDs accept up to 96 ASCII letters, digits or `._:-`. Reuse a request ID only with the same client, session, policy and validated request. Changing the model or policy requires a new session. A live pin that no longer fits fails closed. Start a new session to switch explicitly. The mock router's synthetic cache observations and repair scripts never enter live selection.

## Accounting and recovery

```mermaid
flowchart TD
    A["Authenticated call"] --> B{"Existing request ID?"}
    B -->|Completed and identical| C["Return saved reply"]
    B -->|Conflict or unsettled| D["Return 409"]
    B -->|New| E["Check limits and reserve in SQLite"]
    E --> F["Call provider outside transaction"]
    F -->|Valid usage| G["Settle charge and encrypt reply"]
    F -->|Explicit rejection| H["Release reservation"]
    F -->|Uncertain outcome| I["Keep reservation for review"]
```

The router estimates prompt size as UTF-8 content bytes plus 16 units per message and 32 per request. It reserves the estimated full-price input plus the requested output limit and ranks eligible models by that amount. This heuristic can underestimate provider usage. Enforce independent provider-side spending controls. For each valid response the ledger charges actual reported tokens at the configured rates, rounded up once to a microdollar. It discounts only provider-reported cached input. If usage exceeds the reservation, Nexus records the full amount and emits an overrun event.

A SQLite write transaction reserves funds and claims the request and session before provider I/O. The SDK makes no automatic retries. Successful settlement atomically records usage, encrypted replay data and the session pin. The service keeps request records for 24 hours from dispatch. After that, reusing an ID can trigger a new charge. This is a bounded replay guarantee. A network failure can still leave the external outcome unknown.

| Symptom | Action |
| --- | --- |
| `409 request_pending` or `session_busy` | Wait for the first call to finish, then retry with the same IDs and body. |
| `409 request_conflict` | Check for a mismatched session, body or policy. Use a fresh ID for a genuinely new operation. |
| `429 rate_limited` or `daily_budget_exhausted` | Wait for the corresponding window to reset. New session IDs do not reset client limits. |
| Provider 400, 401, 403, 404, 422 or 429 | The ledger records a rejection and releases the reservation. Resolve the cause before sending a new request ID. |
| Timeout, invalid usage, ambiguous provider failure or interrupted dispatch | Verify the original trace against provider records before any fresh dispatch. Unresolved reservations count against the original UTC day. Abandoned pending rows become unknown after the deadline plus a 30-second grace period during maintenance. |
| Storage or settlement failure | Restore database access and check the original request ID first. A lost gateway response does not prove the provider failed. |

## Observability

Each response includes `x-nexus-trace-id`. Successful replays include `x-nexus-replayed: true`. JSON logs include route, status, duration, outcome and trace ID. The [tracing module](../nexus_telemetry.py) emits request, selection, provider and settlement spans with OTLP export enabled. No prompt, answer, API key or client-supplied ID is added to telemetry. Keep SDK debug logging disabled.

Scrape `/metrics` using the separate metrics token. Example PromQL queries follow.

```promql
histogram_quantile(0.95, sum by (le, route) (rate(nexus_request_seconds_bucket[5m])))
sum by (outcome) (increase(nexus_events_total[5m]))
sum by (alias, kind) (rate(nexus_tokens_total[5m]))
nexus_daily_micros{state="unknown"}
```

Watch unknown charges, reservation overruns, failed maintenance, high provider latency and sustained 5xx responses. Counters and histograms reset on process restart. Daily call and cost gauges read directly from the database. To inspect a charge, search the local ledger by the original server trace ID. Keep the database and backups restricted to operators.

```sql
SELECT trace_id, datetime(started, 'unixepoch'), model, state, reserved, cost,
       input_tokens, cached_tokens, output_tokens
FROM calls WHERE state IN ('pending', 'unknown') ORDER BY started DESC LIMIT 50;
```

## Storage and rollout

The service stores keyed digests of client names and IDs, encrypted replies, and plaintext accounting metadata. Prompts are never written directly. A reply can quote prompt text. Deletion is logical, so protect the volume and backup copies. Use SQLite's online backup API or stop the service before copying its database. Keep the data key in a separate secret store. Test restores in an isolated environment. Restoring an older snapshot can lose recent reservations and replay keys. Reconcile provider activity before resuming traffic.

On startup the service initializes an empty database and rejects unknown schema versions or mismatched keys. Never replace a failed volume with a fresh database while requests are in flight. Preserve the same client name when rotating its bearer token. The current schema requires the original data key.

Before rollout, verify the mounted volume, restart replay, token isolation, account pricing, metrics access, collector delivery and one authorized provider call. Exercise representative concurrency and failure cases under the intended workload. Deploy to one host, drain before upgrades and keep the previous image and a verified backup for rollback. Avoid shared network filesystems and independent replicas with separate ledgers.
