# Contributing to Nexus

To report a bug, [open an issue](https://github.com/mokakrishna21/Nexus/issues/new/choose) with a minimal example, the commit or release, your Python version, and the expected and actual results. Use synthetic data and remove credentials and private payloads.

## Local setup

Use Python 3.11 or later. The router and offline benchmarks use the standard library. The HTTP tests also need the gateway and test dependencies.

```bash
git clone https://github.com/mokakrishna21/Nexus.git
cd Nexus
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -B -m unittest discover -v
```

On Windows PowerShell, activate the environment with `.venv\Scripts\Activate.ps1`.

## Find the right test

| Change | Focused check | Example |
| --- | --- | --- |
| Candidate selection | `python -m unittest test_nexus_router` | A warm model still needs enough budget for a cold call. |
| API and session state | `python -m unittest test_nexus_gateway test_nexus_session` | Concurrent retries return the same completion. |
| Service edits | `python -m unittest test_nexusbench` | A repeated operation ID produces a single write. |
| Invoice scoring | `python -m unittest test_nexus_replay` | A missing receipt blocks the update. |

## Add a benchmark case

1. Start with a synthetic example from [the invoice fixtures](nexusbench_invoices.json). Give it a unique ID and include only the fields needed to reproduce the behavior.
2. Keep the expected final state separate from the steps. The router and verifier use only information available at the time of the action.
3. Run `python -B nexus_replay.py --trace` and inspect the steps for each policy. Check both the final state and the cost of rejected attempts.
4. Follow the [scoring guide](docs/invoices.md) to update recorded results when the behavior changes. Explain any difference in the totals and keep the README table in sync.

## Submit a pull request

Create a focused branch from `main`. Include a regression test for a bug fix and keep tests independent of provider credentials and network access. Update the [README](README.md) and [changelog](CHANGELOG.md) for user-visible changes. Describe the checks you ran and link the issue if one exists.

Wait for maintainer review and passing CI before merging. By contributing, you agree to license your work under the [MIT license](LICENSE). Submit only material you have the right to contribute.

## Release checklist

1. Verify the tests and demos from a clean checkout and check CI for the release commit.
2. Record shipped changes and known limitations in [CHANGELOG.md](CHANGELOG.md).
3. Tag the verified commit and publish matching GitHub release notes. Label simulated results clearly.
