# Nexus

**Cache-aware model routing and verifier-guided recovery for tool-using AI agents**

Nexus is a research and engineering project for routing long-running agent workflows across language models. It asks whether an agent can use lower-cost models for routine steps, reuse prompt prefixes when there is evidence of a cache hit, and spend more on recovery when a workflow gets stuck. The primary outcome is **cost per successfully completed task**, reported alongside end-to-end success.

**Status:** Early development. The v0.2.0 preview includes a local mock gateway, the first deterministic NexusBench fixture, and automated tests. The broader gateway and research experiments are planned. [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [MIT License](LICENSE)

## Try v0.2.0

Use Python 3.11 or later. Gateway responses and workflow inputs are synthetic, and the demo runs without model-provider credentials.

```bash
git clone https://github.com/mokakrishna21/Nexus.git
cd Nexus
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn nexus_gateway:app --host 127.0.0.1 --port 8000
```

From a second terminal, check the gateway and request a mock completion.

```bash
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"nexus-auto","messages":[{"role":"user","content":"Hello Nexus"}],"stream":false}'
```

The local FastAPI gateway implements `GET /health` and non-streaming `POST /v1/chat/completions`. It accepts plain-text messages with the `nexus-auto` alias, selects an eligible mock candidate using the existing router, and returns an OpenAI-style response with the selected model. Streaming and requests that exceed every model's mock context limit return structured HTTP 400 errors. The preview uses per-request selection and synthetic usage units based on UTF-8 bytes. Keep the mock server bound to localhost.

### Run NexusBench and the tests

From the repository root, activate the virtual environment and run:

```bash
python -B nexusbench.py
python -B nexus_router.py
python -m pip install -r requirements-dev.txt
python -B -m unittest discover -v
```

The [first NexusBench fixture](nexusbench_duration_revision.json) starts with three vehicles for 12 months. It revises the service duration to 24 months and retries the same operation ID. The scorer expects the original request and vehicle count, 72 vehicle-months, and one recorded revision. Tests cover the successful trajectory, stale totals, duplicate effects, conflicting retries, and sandbox reset. The fixture runs as a scripted benchmark with no provider calls.

The standalone router demo still prints the cold, warm, and pinned model decisions. [GitHub Actions](https://github.com/mokakrishna21/Nexus/actions) runs the tests and both demos on Python 3.11 and 3.13.

## Research question

Can session-aware routing reduce cost per successful task relative to per-request routing while preserving task success? The follow-on study asks whether verifier feedback and estimates of the remaining cost can further improve decisions about retries, escalation, and when to stop.

For example, a synthetic invoice workflow asks an agent to reconcile a suspected duplicate against a purchase order and goods receipt. Success requires calculating the discrepancy, citing the supporting records, and marking the invoice for review in a simulated workflow. The agent earns credit for the evidence and final state. A verifier blocks a proposed update that violates a required check and returns a typed error the router can use to decide whether to attempt recovery.

## V3.1 implementation

V3.1 starts with a local, mock-first Python gateway. The design combines session state, model eligibility, and conservative prefix-cache estimates with a deterministic agent harness and a reproducible evaluation pipeline. The diagram shows the planned system.

```mermaid
flowchart LR
    Client["OpenAI SDK or agent harness"] --> Gateway["FastAPI gateway"]
    Gateway --> Router["Session and routing policy"]
    Router <--> Cache["Scoped prefix evidence"]
    Router --> Ledger["Budget reservation"]
    Ledger --> Provider["LiteLLM or mock adapter"]
    Provider --> Usage["Response and usage normalization"]
    Usage --> Gateway
    Usage --> Cache
    Usage --> Ledger
    Gateway --> Client
    Client --> Tools["Synthetic tools and validators"]
    Tools --> Scorer["Final-state evaluator"]
    Router --> Records["SQLite records and local traces"]
    Usage --> Records
    Scorer --> Records
    Records --> Reports["Parquet reports and Streamlit"]
```

- **Gateway and adapters.** A FastAPI service exposes non-streaming OpenAI-compatible chat and tool calls. A typed adapter checks provider capabilities and normalizes usage. The core plan uses a mock adapter for local runs, one verified provider for any initial live study, and a second-provider stub for interface tests.
- **Session routing.** The router checks tool and context requirements, model eligibility, quality rules, and budget before ranking candidates. Fixed aliases let clients request a specific configured tier. An automatic policy can pin the model for the session or defer the pin until the configured user-turn boundary.
- **Bounded recovery.** Validated schema errors, invalid tool arguments, or repeated actions with unchanged state can trigger recovery. Provider timeouts and rate limits use a separate retry path. Session policies allow at most one model switch. The harness owns tool execution and uses idempotency to protect state-changing operations.
- **Cache-aware selection.** A prior verified cache read or write can inform the expected cost of a matching stable prefix. Evidence is scoped to the session, provider namespace, exact model version, and cache configuration. Unknown, stale, or unsupported evidence receives zero predicted discount. Cache eligibility influences the ranking of qualified models.
- **Budget and accounting.** The ledger reserves a conservative cold-path cost before dispatch, including possible cache writes and allowed retries. It reconciles provider-reported usage after the call and records unresolved usage explicitly. Rate schedules, usage semantics, retry costs, and cache read and write categories remain traceable to the run.
- **Observability and reproducibility.** OpenTelemetry ties model decisions, calls, validation events, and final outcomes together. SQLite stores run state and budget entries, and Parquet supports offline analysis. Streamlit is planned for experiment summaries, routing and cache inspection, and agent timelines. Raw prompts, tool payloads, and credentials are excluded from telemetry by default.

### Routing policies

| Policy | Planned behavior |
| --- | --- |
| Fixed cheap, balanced, and strong | Run each configured tier as a reference point. |
| Random, rule-based, and semantic nearest-neighbor | Provide reproducible baselines for held-out offline evaluation. |
| Learned quality router | Estimate success from archived single-call outcomes using only features available before inference. |
| S1 · Cache-aware session pinning | Pick the lowest expected-cost qualified tier and keep the pin unless an allowed switch is triggered. |
| S2 · Cache-aware deferred pinning | Start on a qualified provisional tier, then select a pin after the configured user-turn threshold. |
| R1 · Cache-aware per-request routing | Choose on every model call using the same eligibility rules and cache estimator as the session policies. |
| R0 · Cache-blind ablation | Disable the predicted discount in mock tests to isolate the effect of cache evidence on selection. |

A representative mock test compares a lower-priced cold model with an eligible warm model whose expected total cost is lower. A second test verifies that a warm model without required tool support remains ineligible.

### Proposed local API

| Method | Endpoint | Purpose |
| --- | --- | --- |
| POST | `/v1/chat/completions` | Generate a non-streaming response with `nexus-auto` or a fixed alias. Unsupported streaming returns HTTP 400. |
| GET | `/v1/models` | List configured model aliases. |
| GET | `/health`, `/ready` | Report liveness and readiness. |
| POST | `/v1/routing/predict` | Preview eligible candidates and the routing decision without generating a response. |
| POST | `/v1/session/event` | Accept authenticated validation and workflow events from the harness. |
| POST | `/v1/feedback` | Record an authenticated final outcome with idempotency. |
| GET | `/v1/runs/{id}` | Read an authorized local run summary. |

The client can supply `x-nexus-session-id` to carry routing state across calls and `x-nexus-request-id` for request tracking. A request without a session ID gets an ephemeral session. The first implementation is designed for local development with a single gateway process.

## V3.1 evaluation

| Track | Planned evidence |
| --- | --- |
| Archived routing | Evaluate fixed, rule-based, semantic, and learned policies on matched single-call outcomes from RouterBench or a compatible dataset, subject to access and terms. Group related tasks before splitting to limit leakage. |
| NexusBench fixtures | Expand the service-duration fixture into 16 synthetic procurement and service-management cases for multi-turn corrections, argument validation, retries, idempotency, and final-state checks. Use a resettable environment and deterministic mock adapters. |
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

## How results will be reported

```text
cost per successful task =
    total policy inference spend across all attempts / number of successful tasks
```

The numerator includes failed attempts, retries, and attributable routing inference costs. Simulator and judge costs are tracked separately. Zero-success runs report total spend and an undefined cost per success. Reports will include raw successes and denominators, paired outcomes, missing runs, cache reads and writes, switch and repair rates, constraint violations, and latency. Each report will identify whether its evidence came from an archive, mock fixtures, or live experiments.

## Development roadmap

| Milestone | Planned output |
| --- | --- |
| Foundation | Pin dependencies and benchmark versions. Build adapter contracts, mock usage fixtures, and a persistent budget ledger. |
| Offline routing and cache | Normalize archived outcomes, add grouped evaluation splits, and verify cache-aware ranking in deterministic tests. |
| Gateway and harness | Extend the mock API with session routing and typed recovery events, and grow NexusBench to 16 fixtures. |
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
