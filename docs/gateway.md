# Offline gateway guide

For real provider calls, durable storage and telemetry, use the [live gateway](operations.md).

Run a single worker on localhost. The gateway has no authentication, tenant separation, durable storage or external inference. Use synthetic text and opaque IDs. Anyone with access to the process can reuse a session ID.

```bash
python -m pip install -r requirements.txt
python -m uvicorn nexus_gateway:app --host 127.0.0.1 --port 8000
```

## Reproduce a cache-aware decision

In a second terminal, run this standard-library client within a minute. It sends one long request and previews a shorter follow-up with the same instructions. Run it again to start a new session.

```python
import json
from urllib.request import Request, urlopen
from uuid import uuid4

session = uuid4().hex

def call(path, text, request_id):
    body = {"model": "nexus-auto", "messages": [
        {"role": "system", "content": "Reconcile the invoice."},
        {"role": "user", "content": text},
    ]}
    headers = {
        "Content-Type": "application/json",
        "x-nexus-session-id": session,
        "x-nexus-request-id": request_id,
        "x-nexus-policy": "r1",
    }
    req = Request("http://127.0.0.1:8000/v1/" + path, json.dumps(body).encode(), headers)
    with urlopen(req, timeout=5) as response:
        return json.load(response)

first = call("chat/completions", "x" * 1100, "one")
preview = call("routing/predict", "Check again", "two")
second = call("chat/completions", "Check again", "two")
retry = call("chat/completions", "Check again", "two")
assert first["nexus"]["charged_micros"] == 120
assert preview["remaining_before_micros"] == 480
assert preview["model"] == "mock-balanced" and preview["used_cache_estimate"]
assert second["nexus"]["remaining_after_micros"] == 420
assert retry == second
print(preview)
```

The first input exceeds the cheap tier's context limit. The second fits both tiers. A matching prefix brings the balanced estimate to 60 units, below the cheap tier's 90. The router still requires enough budget for a cold call at 120. Repeat with `r0` to see the second request select `mock-cheap` and leave 390 units. Adjust the assertions accordingly.

## API contract

| Endpoint | Behavior |
| --- | --- |
| `GET /health` | Identifies mock mode. |
| `GET /v1/models` | Lists `nexus-auto`, `mock-cheap` and `mock-balanced`. |
| `POST /v1/chat/completions` | Returns an OpenAI-style synthetic response. The extra `nexus` object reports the policy, reason, estimate, required cold budget, simulated charge and balances. |
| `POST /v1/routing/predict` | Scores a fresh call against current state. The `rejected_by` map lists hard constraints for each considered tier. An empty list means the tier passes those checks. A pin may still control selection. |

Both POST routes take `model`, a nonempty `messages` array and optional `stream: false`. Messages contain a role (system, developer, user or assistant) and text content. Tool execution lives in the offline fixtures. Unsupported fields and streaming return HTTP 400. A preview ignores replay IDs and never allocates a session, refreshes a timer, creates evidence or consumes budget. It cannot reserve capacity for the next request.

| Header | Contract |
| --- | --- |
| `x-nexus-session-id` | Enables shared state. Without it, each call starts fresh. Send the full desired input on each turn. Nexus stores no conversation history. |
| `x-nexus-request-id` | With a session ID, repeating the same validated body and policy returns the original completion and its original balance. A conflicting body returns HTTP 409. Without a session, retries are independent. |
| `x-nexus-policy` | Use with `nexus-auto`. Send the same policy on every call. Named sessions default to `s1`, ephemeral calls to `r1`. Fixed aliases replace the policy. Changing policy or model within a session returns HTTP 409. |

IDs use 1–96 ASCII letters, digits, periods, underscores, colons or hyphens. Duplicate headers are rejected. The process retains at most 512 active sessions for 900 seconds after their last new completion. At capacity a new session receives HTTP 503. Session expiry and process restarts discard replay protection, pins and balances. A process lock covers lookup, simulated dispatch and commit. It provides no cross-worker coordination.

## Request flow

```mermaid
flowchart TD
    Input["Validated request"] --> Retry{"Saved completion for these IDs?"}
    Retry -->|Same input| Reuse["Return original reply"]
    Retry -->|Different input| Conflict["Return HTTP 409"]
    Retry -->|New call or preview| Select["Check eligibility and rank models"]
    Select -->|No eligible model| Stop["Return HTTP 400"]
    Select -->|Preview| Inspect["Show route without changing state"]
    Select -->|Completion| Capacity{"Session capacity available?"}
    Capacity -->|No| Full["Return HTTP 503"]
    Capacity -->|Yes| Apply["Apply mock charge and return reply"]
```

A preview skips the replay lookup. If you send a request ID from an earlier call to the preview endpoint, it evaluates the current state. Repeating the actual completion with the same session, request ID, policy, and body returns the saved result.

## Decision rules

1. Count UTF-8 bytes of message content plus one unit per message. Add 64 output units for the context check. Limits are 1,024 for cheap and 4,096 for balanced.
2. Enforce a 160-unit call limit and a 600-unit starting session balance using integer mock costs. Reject insufficient cold budget even for a predicted hit. A denied call costs zero.
3. With `s1`, pin the first selection. Allow one upward switch if the context outgrows cheap. With `r1`, rank again every call. With `r0`, ignore cache evidence in ranking while keeping the same simulated billing rules. Fixed aliases never fall back.
4. A successful balanced call with leading system or developer messages records one synthetic cache observation. The key covers the exact ordered instruction prefix, session, mock namespace, model version and cache configuration. Only the most recent such prefix is remembered. A matching read within 60 seconds costs 60 units and renews the observation. A miss costs 120. Cheap always costs 90.
5. The store keeps process-keyed HMACs of prefixes and replay inputs, plus opaque IDs, mock replies and routing state. Changing the prefix removes the discount for that input. No client header can declare a hit.

See [the shared session engine](../nexus_session.py) and [HTTP regression tests](../test_nexus_session.py).
