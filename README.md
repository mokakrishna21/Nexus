# Nexus

Nexus is a local gateway for testing how AI agents choose models, handle retries and track costs across a session. It runs offline with synthetic responses and prices. No API key is required.

[Gateway guide](docs/gateway.md) · [Benchmark results](docs/invoices.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)

## Quick start

Use Python 3.11 or later. The router and benchmarks use only the standard library.

```bash
git clone https://github.com/mokakrishna21/Nexus.git
cd Nexus
python -B nexus_replay.py
```

Add `--trace` to see each model choice, charge, verification error and final state. Run `python -B nexusbench.py` for the service-duration example or `python -B nexus_router.py` to compare cold, warm and pinned routes.

## Start the gateway

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -B -m unittest discover -v
python -m uvicorn nexus_gateway:app --host 127.0.0.1 --port 8000
```

From a second terminal, preview the route and then make the call.

```bash
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/v1/models
for endpoint in routing/predict chat/completions; do
  curl -fsS "http://127.0.0.1:8000/v1/$endpoint" \
    -H 'Content-Type: application/json' \
    -H 'x-nexus-session-id: demo' \
    -H 'x-nexus-request-id: first' \
    -d '{"model":"nexus-auto","messages":[{"role":"user","content":"Hello Nexus"}]}'
  echo
done
```

The preview leaves the session untouched. The completion selects `mock-cheap` and leaves 510 of 600 mock units. Repeat the completion with the same IDs and body to receive the original reply without a second charge.

Keep the gateway on localhost with one worker. It accepts non-streaming text messages. Sessions expire after 15 minutes of inactivity and disappear on restart. See the [gateway guide](docs/gateway.md) for the warm-cache demo, policy headers, fixed aliases, error responses and limitations.

## How it works

```mermaid
flowchart TD
    API["Chat or preview"] --> Route["Check constraints and rank models"]
    Replay["Invoice replay"] --> Route
    Route -->|Preview| Explain["Return decision only"]
    Route -->|Eligible call| Charge["Apply mock charge and update session"]
    Route -->|No eligible model| Stop["Stop without dispatch"]
    Charge -->|Chat| Reply["Return completion and balance"]
    Charge -->|Replay| Verify["Verify proposed action"]
    Verify -->|Repair allowed| Route
    Verify -->|Valid or terminal| Grade["Grade final state"]
```

The [router](nexus_router.py) filters candidates against hard limits before ranking them. The [session engine](nexus_session.py) calculates the next session state. The [gateway](nexus_gateway.py) commits that change once per new completion. The [offline harness](nexus_replay.py) uses the same engine and keeps the grader's expected answer outside the routing path.

[GitHub Actions](https://github.com/mokakrishna21/Nexus/actions) runs the test suite and demos on Python 3.11 and 3.13. The tests also regenerate the invoice comparison in memory and check it against the saved summary.

## Benchmark results

The [invoice benchmark](docs/invoices.md) runs eight scripted workflows under six routing policies. In the duplicate-invoice case, the first request needs the larger model. Both models can handle the next two requests. Reusing the larger model’s cached instructions costs 60 mock units per repair, while switching to the smaller model costs 90.

| Routing policy | Tasks completed | Mock units per success |
| --- | ---: | ---: |
| Fixed cheap | 4/8 | 270 |
| Fixed balanced | 6/8 | 240 |
| Per request, ignoring cache | 6/8 | 250 |
| Per request, using cache | 6/8 | 240 |
| Session pinning | 6/8 | 240 |
| Session pinning with verifier-triggered escalation | 6/8 | 255 |

Cost per success includes all charged attempts, including failed ones. Two cases deliberately stop before writing anything. One attempts an unauthorized payment, and the other exhausts its repair limit. The scripts supply the same responses to every policy, so the [recorded results](docs/invoices-v1.json) measure routing and accounting only.

The separate [service-duration example](nexusbench_duration_revision.json) extends service for three vehicles from 12 to 24 months, then retries the same operation. The test checks for 72 vehicle-months and exactly one recorded change.

## Contributing

See the [contribution guide](CONTRIBUTING.md) for local checks and pull requests. Nexus is available under the [MIT license](LICENSE).
