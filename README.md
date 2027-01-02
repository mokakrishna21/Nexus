# Nexus

**A local LLM routing gateway and a test harness for agent recovery**

When a workflow goes wrong, should the agent retry on its current model or switch to a stronger one? Nexus lets you replay that decision, inspect every charge and check whether the final state is correct.

**Current scope** · A single-process FastAPI mock gateway, session and per-request routing, and nine deterministic workflow fixtures. All responses, costs and cache events are synthetic. No API key is needed.

[Gateway guide](docs/gateway.md) · [Benchmark results](docs/invoices.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)

## Run the comparison

Use Python 3.11 or later. From a checkout, these commands need only the standard library.

```bash
python -B nexus_replay.py
python -B nexus_replay.py --trace
python -B nexusbench.py
python -B nexus_router.py
```

The [invoice replay](docs/invoices.md) compares six policies on eight identical scripts. In the duplicate case, the first input requires the larger tier. The next two fit either model. Reusing the larger model's warm prefix costs **60 mock units per repair** versus **90** for switching to the smaller model.

Across all eight scripts, the pinned policy and its verifier-triggered escalation variant both completed **6 of 8** tasks. Escalating cost **255** units per success compared with **240** for ordinary pinning. The scripts hold proposals fixed, so these numbers measure routing behavior and accounting only. [View the recorded run](docs/invoices-v1.json).

The separate [service-duration fixture](nexusbench_duration_revision.json) revises three vehicles from 12 to 24 months, then retries the same operation. Success requires 72 vehicle-months and exactly one revision.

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

The [router](nexus_router.py) filters candidates against hard limits before ranking them. The [session engine](nexus_session.py) returns a proposed state change. The [gateway](nexus_gateway.py) commits that change once per new completion. The [offline harness](nexus_replay.py) uses the same engine and keeps the grader's expected answer outside the routing path.

[GitHub Actions](https://github.com/mokakrishna21/Nexus/actions) runs test discovery and the original demos on Python 3.11 and 3.13. The tests also regenerate the invoice comparison in memory and check it against the saved summary.

## Research question

Can session-aware routing reduce cost per successful task relative to per-request routing while preserving task success? The follow-on study asks whether verifier feedback and estimates of the remaining cost can further improve decisions about retries, escalation, and when to stop.

For example, a synthetic invoice workflow asks an agent to reconcile a suspected duplicate against a purchase order and goods receipt. Success requires calculating the discrepancy, citing the supporting records, and marking the invoice for review in a simulated workflow. The agent earns credit for the evidence and final state. A verifier blocks a proposed update that violates a required check and returns a typed error the router can use to decide whether to attempt recovery.

## V3.1 research roadmap

The next steps are persistent accounting, normalized provider usage and an authenticated harness for tool events. The local gateway currently keeps state in memory. Future work includes a SQLite ledger for reservations and recovery, privacy-preserving OpenTelemetry traces, Parquet exports and a Streamlit experiment viewer.

| Policy | Availability |
| --- | --- |
| Fixed cheap and balanced, S1 session pin, R1 per-request, R0 cache-blind | Local mock API and offline replay |
| S1 with verifier escalation | Offline invoice replay only |
| Fixed strong, S2 deferred pin, random, rule-based, semantic and learned routers | Planned |

The proposed API extensions are readiness checks, authenticated session events, idempotent outcome feedback and authorized run summaries. Provider adapters, real tool calls and live evaluation remain future work.

## V3.1 evaluation

| Track | Planned evidence |
| --- | --- |
| Archived routing | Evaluate fixed, rule-based, semantic, and learned policies on matched single-call outcomes from RouterBench or a compatible dataset, subject to access and terms. Group related tasks before splitting to limit leakage. |
| NexusBench fixtures | Grow the current nine development fixtures to 16 synthetic cases for multi-turn corrections, argument validation, retries, idempotency, and final-state checks. Use a resettable environment and deterministic mock adapters. |
| Optional live agent pilot | If authorized and feasible, run matched tasks with fixed tiers, the session policy selected on development data, and R1. Freeze the holdout, scoring rules, policy settings, and stopping protocol before evaluation. |

Archived results address single-call selection. Mock runs test cache, session, and tool behavior under controlled conditions. Live agent runs would measure realized cost, cache use, and task success under the chosen provider and harness.

## Halluminate research proposal

The four-month proposal extends the gateway into a study of **verifier-guided sequential routing** for synthetic financial workflows. It adds a learned policy that chooses among continuing, switching models, retrying a repairable step, and terminating safely. Capability and workflow authorization are hard constraints. Schema, arithmetic, and state-transition validators block invalid state updates and provide typed feedback, with a proposed limit of two repair attempts per checkpoint.

The proposed method trains a calibrated logistic model for eventual task success and a quantile regression model for remaining inference cost. Training data comes from branching at resettable development checkpoints, running each eligible action, and following a common continuation policy. At runtime, Nexus selects the feasible action with the highest predicted success under a conservative remaining-cost bound, breaking near ties by lower expected cost. Final grader labels stay outside the runtime decision path.

| Study component | Proposed design |
| --- | --- |
| Financial workflows | 180 synthetic tasks across supplier selection, invoice and purchase-order reconciliation, and contract exception review. |
| Data split | 60 development tasks across 20 scenario families and 120 held-out tasks across 40 separate families. |
| Transfer | 60 preselected telecom tasks from tau²-Bench, scored with its native evaluator and frozen routing parameters. |
| Comparators | Fixed mini and full models, learned per-request routing, history and cache-aware routing, learned multi-turn utility routing, a verifier-triggered cascade, and Nexus. |
| Final run matrix | Two trials per policy on 180 final tasks across both suites, for 2,520 planned episodes with matched seeds and isolated task state. |
| Reliability targets | At least 20% lower cost per success than the strongest quality-matched adaptive baseline, and 25% lower than fixed full-model inference. The proposed non-inferiority margin is five percentage points against the fixed full model. These are study targets. |

NexusBench graders will check numerical answers, document references, allowed actions, and final state. Binary success requires all required assertions and critical constraints to pass. Partial credit helps diagnose failures. The study plans paired, family-clustered uncertainty intervals and ablations for verifier signals, cache estimates, and remaining-cost lookahead. The release goal is a reproducible research bundle with tasks, graders, seeds, baselines, evaluation scripts, and synthetic traces.

## Reporting live and archived results

```text
cost per successful task =
    total policy inference spend across all attempts / number of successful tasks
```

The numerator includes failed attempts, retries, and attributable routing inference costs. Simulator and judge costs are tracked separately. Zero-success runs report total spend and an undefined cost per success. Reports will include raw successes and denominators, paired outcomes, missing runs, cache reads and writes, switch and repair rates, constraint violations, and latency. Each report will identify whether its evidence came from an archive, mock fixtures, or live experiments.

## Development roadmap

| Milestone | Planned output |
| --- | --- |
| Foundation | Build adapter contracts, provider usage fixtures and a persistent budget ledger. |
| Offline routing and cache | Normalize archived outcomes, add grouped evaluation splits, and verify cache-aware ranking in deterministic tests. |
| Gateway and harness | Connect typed recovery events to the gateway and expand NexusBench to 16 fixtures. |
| Reproducibility and operations | Add trace correlation, spend reconciliation, versioned policy promotion and rollback, mock-only CI, and a local Docker Compose demo. |
| Reporting | Produce a reproducible offline report and Streamlit views. Include live pilot findings only if the pilot runs under the approved protocol. |
| Follow-on research | Scale the financial benchmark, train the checkpoint-based policy, freeze the study, and package the evaluation and report. |

## Contributing and releases

Read the [contribution guide](CONTRIBUTING.md) for reporting reproducible issues, running checks, and opening pull requests. The [changelog](CHANGELOG.md) records shipped changes and known limitations. Tagged versions and release notes live under [GitHub Releases](https://github.com/mokakrishna21/Nexus/releases).

Nexus uses the [MIT License](LICENSE).

## References

- [RouterBench](https://arxiv.org/abs/2403.12031) and [RouteLLM](https://arxiv.org/abs/2406.18665) inform the single-call routing comparisons.
- [MTRouter](https://arxiv.org/abs/2604.23530), [context-guided routing for stateful agents](https://arxiv.org/abs/2610.19292), and [CodeRescue](https://arxiv.org/abs/2607.19338) inform the follow-on routing and recovery comparisons.
- [tau²-Bench](https://github.com/sierra-research/tau2-bench) is the planned source of agent evaluation and telecom transfer tasks.
