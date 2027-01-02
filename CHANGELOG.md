# Changelog

## Unreleased

- Added a [self-hosted CPU image](docs/self-hosting.md) and a resource-limited inference and replay check.
- Added an [authenticated live gateway](docs/operations.md) for OpenAI text completions alongside the offline gateway.
- Added SQLite reservations, daily client limits, encrypted replay across restarts and usage-based settlement.
- Added Prometheus metrics, structured logs, optional OTLP traces, readiness checks and container packaging.
- Added SDK, restart, concurrency, error handling and telemetry tests that use synthetic data and local endpoints.
- Updated the [quick start](README.md#quick-start) and added bug report and pull request templates.
- Added session pinning, per-call routing, fixed aliases, scoped mock cache evidence and a cold-cost budget check. Requests without a session still run independently.
- Added model listing, read-only routing previews and session-scoped replay protection. The local store is bounded and resets on restart.
- Added eight synthetic invoice workflows with pre-write verification, bounded repairs and a six-policy comparison. [Review the scripted results](docs/invoices.md).
- Tightened validation for integer costs, service revision IDs and recorded effect counts.
- Added regression coverage for concurrent requests, cache isolation, replay conflicts, safe stops and reproducibility. No provider calls or live benchmarks are included.

## v0.2.0

- Added a local FastAPI mock gateway exposing health and non-streaming OpenAI-style chat completions. The gateway reuses the router and returns structured errors for streaming, invalid input, and requests with no eligible mock model.
- Added a resettable NexusBench service-duration fixture and a final-state scorer. The fixture checks 72 vehicle-months and exactly one recorded write after a retry.
- Added 14 gateway and benchmark tests, including stale total and duplicate effect regressions. CI ran all 26 tests and both demos on Python 3.11 and 3.13.
- Documented setup, a sample completion request, and how to score the fixture.

## v0.1.0

- Deterministic selection from candidate models using tool support, context limits, minimum quality, and a cold-cost budget bound.
- Scoped, expiring cache observations that can affect expected-cost ranking.
- Session pin retention and explicit outcomes for ineligible pins or empty candidate sets.
- A dependency-free command-line demo for cold, warm, and pinned scenarios.
- Twelve unit and smoke tests, plus GitHub Actions for Python 3.11 and 3.13.
- MIT license, contribution guidelines, and an expanded project README.
