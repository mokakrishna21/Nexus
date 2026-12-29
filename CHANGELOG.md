# Changelog

## v0.2.0

- Added a local FastAPI mock gateway exposing health and non-streaming OpenAI-style chat completions. The gateway reuses the router and returns structured errors for streaming, invalid input, and requests with no eligible mock model.
- Added a resettable NexusBench service-duration fixture and a final-state scorer. The fixture checks 72 vehicle-months and exactly one recorded write after a retry.
- Added 14 gateway and benchmark tests, including stale total and duplicate effect regressions. CI runs all 26 tests and both demos on Python 3.11 and 3.13.
- Documented setup, a sample completion request, and how to score the fixture.

## v0.1.0

First runnable preview of Nexus's offline model selector.

### Added

- Deterministic selection from candidate models using tool support, context limits, minimum quality, and a cold-cost budget bound.
- Scoped, expiring cache observations that can affect expected-cost ranking.
- Session pin retention and explicit outcomes for ineligible pins or empty candidate sets.
- A dependency-free command-line demo for cold, warm, and pinned scenarios.
- Twelve unit and smoke tests, plus GitHub Actions for Python 3.11 and 3.13.
- MIT license, contribution guidelines, and an expanded project README.

The preview accepts fixture costs and cache observations as inputs. Provider calls, the FastAPI gateway, persistent accounting, agent evaluation, and research results remain on the roadmap.
