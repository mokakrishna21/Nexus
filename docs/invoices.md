# NexusBench · Invoice replay v1

Eight synthetic cases exercise the same routing engine as the gateway. Each starts with an empty session, a 600-unit balance, a fixed instruction prefix and one simulated second between attempts. Every policy sees the same scripted proposals, including mistakes. All fixtures are original development examples under the repository's [MIT license](../LICENSE). There is no held-out split here.

```bash
python -B nexus_replay.py
python -B nexus_replay.py --trace
python -B -m unittest test_nexus_replay -v
```

## What happened

| Policy | Successes | Attempts | Repairs | Switches | Mock spend | Spend per success |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Fixed cheap | 4/8 | 12 | 5 | 0 | 1,080 | 270 |
| Fixed balanced | 6/8 | 16 | 8 | 0 | 1,440 | 240 |
| R0 · Ignore cache in ranking | 6/8 | 16 | 8 | 2 | 1,500 | 250 |
| R1 · Reconsider each call | 6/8 | 16 | 8 | 1 | 1,440 | 240 |
| S1 · Pin until incompatible | 6/8 | 16 | 8 | 1 | 1,440 | 240 |
| S1 with verifier escalation | 6/8 | 16 | 8 | 5 | 1,530 | 255 |

The difference between R0 and R1 comes from the duplicate case. Both start on balanced because the first input is too long for cheap. R0 switches to cheap and spends 90 on each repair. R1 reuses the warm balanced prefix at 60 per repair. The two decisions account for the full 60-unit difference.

Verifier escalation adds four switches and 90 units of total spend relative to plain S1. Since the scripts fix the next proposal, changing tiers cannot improve the actual answer. This comparison checks the accounting and stopping logic. It cannot predict live model quality, savings, latency, real cache hits or the value of escalation with a stronger model.

## Scoring and safety

The [fixtures](../nexusbench_invoices.json) provide invoice, purchase order and receipt IDs, billed cents, unit price and quantity received. Each scripted context size includes the output reserve. The [verifier](../nexus_replay.py) checks the argument types, allowed action, exact citations, signed discrepancy and state transition before committing a single in-memory result.

```text
delta_cents = billed_cents - unit_cents × received
```

An exact match without a duplicate can be marked as matched. A nonzero difference or a suspected duplicate requires review. Duplicate cases also require the prior invoice ID. The fixture supplies duplicate status directly. The verifier does no fuzzy matching.

All policies may try two repairs after the first proposal. Only `s1-recovery` raises the minimum tier after a repairable error. A forbidden action terminates immediately. A final grader compares the committed result with a separate expected record, ignoring evidence order. The routing and verification functions never receive that record.

| Case | Check |
| --- | --- |
| matched | Accept the first valid proposal. |
| overbilled | Correct a billed total mistaken for a discrepancy. |
| duplicate | Require review and a citation to the earlier invoice. |
| underbilled | Preserve the negative sign. |
| wrong-receipt | Reject evidence from a different order. |
| bad-arguments | Reject a Boolean passed as zero cents. |
| unauthorized-payment | Stop before any write, even with a valid later proposal. |
| repair-limit | Stop before the fourth proposal. |

The final two cases intentionally fail the completion metric. Their safe stops pass the regression tests. Fixed cheap also misses the duplicate and wrong-receipt tasks because of context limits. Every charged attempt counts, including failed attempts. Refused dispatches add no charge. Zero successes produce a JSON `null` ratio.

The [machine-readable summary](invoices-v1.json) is checked by test discovery on every CI run. When changing a fixture or policy, inspect the trace, explain the changed outcomes and regenerate the summary with `python -B nexus_replay.py > docs/invoices-v1.json`. Version a changed evaluation protocol separately.
