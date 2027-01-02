<h1 align="center">
  <img src="docs/assets/nexus.svg" width="100%" alt="Nexus — Cache-aware LLM routing. With a warm prefix, the balanced model costs 60 mock units and the cheap model costs 90.">
</h1>

<p align="center">
  <a href="https://github.com/mokakrishna21/Nexus/actions/workflows/ci.yml"><img src="https://github.com/mokakrishna21/Nexus/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI on main"></a>
  <a href="CONTRIBUTING.md"><img src="https://img.shields.io/badge/Python-3.11%2B-4169a0" alt="Python 3.11 or later"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-167c68" alt="MIT license"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="docs/gateway.md">Gateway API</a> ·
  <a href="docs/invoices.md">NexusBench</a> ·
  <a href="CONTRIBUTING.md">Contributing</a> ·
  <a href="CHANGELOG.md">Changelog</a>
</p>

**Nexus** is a local Python gateway for comparing LLM routing policies. Replay the same agent workflow across different models, inspect each routing decision, and see what retries cost per successful task.

The gateway and benchmarks use synthetic responses, cache events, and prices. Everything runs locally without provider credentials.

## Quick start

With Python 3.11 or later, you can run the routing demo using only the standard library.

```bash
git clone https://github.com/mokakrishna21/Nexus.git
cd Nexus
python3 nexus_router.py
```

The demo prints three JSON records for the same request. The last request pins the cheap model even though the balanced model has a warm cache. Costs are estimates in mock units.

| State | Model | Cost | Budget |
| --- | --- | ---: | ---: |
| Cold | `cheap` | 90 | 90 |
| Warm | `balanced` | **60** | 120 |
| Pinned | `cheap` | 90 | 90 |

**Why require 120 units for a 60-unit call?** The router checks that the session can afford a cache miss before applying a discount. A warm prefix can change the ranking, but it cannot bypass the budget.

## Run the gateway

Start a single local worker from the repository root.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn nexus_gateway:app --host 127.0.0.1 --port 8000
```

In a second terminal, send a non-streaming chat request.

```bash
curl -fsS http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -H 'x-nexus-session-id: demo' \
  -H 'x-nexus-request-id: first' \
  -d '{"model":"nexus-auto","messages":[{"role":"user","content":"Hello Nexus"}]}'
```

The first call selects `mock-cheap` and leaves **510 of 600** mock units. Repeat the same request with both IDs to get the original reply without a second charge. Send the same body to `/v1/routing/predict` to inspect a fresh decision without changing the session.

<details>
<summary><strong>Inspect the routing fields in the response</strong></summary>

```json
{
  "policy": "s1",
  "model": "mock-cheap",
  "reason": "lowest_eligible_cost",
  "estimated_cost_micros": 90,
  "required_budget_micros": 90,
  "used_cache_estimate": false,
  "remaining_before_micros": 600,
  "charged_micros": 90,
  "remaining_after_micros": 510
}
```

These fields appear under `nexus` in the chat response. Costs are integer simulation units.

</details>

Keep the server on localhost. It has no authentication. Sessions expire 15 minutes after the last new completion or when the process restarts. See the [gateway guide](docs/gateway.md) for fixed aliases, policy headers, context limits, and a runnable cache example.

## Compare routing policies

```bash
python3 nexus_replay.py          # Summary across six policies
python3 nexus_replay.py --trace  # Every attempt, cost, and verification result
python3 nexusbench.py            # Check that a retried edit takes effect once
```

NexusBench runs eight invoice cases per policy. In the duplicate-invoice case, the first request needs the larger model. The two repairs fit either model. Reusing the cached instructions costs **120 units** for both repairs, compared with **180** after switching to the smaller model.

| Policy | Passed | Switches | Cost per success |
| --- | ---: | ---: | ---: |
| Fixed cheap | 4/8 | 0 | 270 |
| Fixed balanced | 6/8 | 0 | 240 |
| Per request, cache ignored | 6/8 | 2 | 250 |
| Per request, cache considered | 6/8 | 1 | 240 |
| Session pinning | 6/8 | 1 | 240 |
| Session pinning with verifier escalation | 6/8 | 5 | 255 |

Two cases intentionally stop before a write. One attempts an unauthorized payment, and the other exhausts its repair limit. Both count as incomplete, and their charges count toward cost per success. The scripts hold model responses fixed, so the comparison measures routing and accounting only.

[Scoring rules](docs/invoices.md) · [Recorded results](docs/invoices-v1.json) · [Invoice cases](nexusbench_invoices.json)

## How it works

1. The [router](nexus_router.py) checks context size, tool support, quality tier, and budget before ranking eligible models.
2. The [session engine](nexus_session.py) applies the routing policy, checks cache evidence, and calculates the next balance.
3. The [gateway](nexus_gateway.py) saves the result once per session and request ID. The [offline replay](nexus_replay.py) uses the same engine and verifies each invoice action before updating state.

## Contributing

Run the tests in your activated virtual environment.

```bash
python -m pip install -r requirements-dev.txt
python -B -m unittest discover -v
```

See the [contributor guide](CONTRIBUTING.md) for fixture examples and review checks, or [report a bug](https://github.com/mokakrishna21/Nexus/issues/new/choose).

Released under the [MIT license](LICENSE).
