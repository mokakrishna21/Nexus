# Contributing to Nexus

Nexus starts with deterministic, offline routing. Useful early contributions include reproducible routing edge cases, synthetic workflow fixtures, and clearer documentation of assumptions.

## Report a bug or propose a change

Use [GitHub Issues](https://github.com/mokakrishna21/Nexus/issues) if you have repository access. Include the commit or release, Python version, minimal reproduction, and expected and observed behavior. For a design proposal, explain the use case and how you would verify the change with a mock or synthetic case. Use synthetic examples and remove credentials, private documents, and provider payloads from reports.

## Develop locally

Use Python 3.11 or later. The router and benchmark demo use the standard library. The gateway and its HTTP tests use the dependencies in the requirements files.

```bash
git clone https://github.com/mokakrishna21/Nexus.git
cd Nexus
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -B -m unittest discover -v
python -B nexus_router.py
python -B nexusbench.py
python -B nexus_replay.py --trace
```

For a routing change, add a focused fixture that exercises the normal entry point. Keep cost examples reproducible and label mock prices and outcomes. Keep tests independent of provider credentials, live APIs, and network access. For benchmark changes, describe data provenance, redistribution terms, scoring, and how held-out families are isolated.

For changes affecting the invoice comparison, follow the [replay and scoring guide](docs/invoices.md). Test discovery checks the saved results.

## Open a pull request

1. Create a branch from `main` and keep the change focused.
2. Run the tests and demo. Update the README when behavior changes, and record user-visible changes in the changelog.
3. Describe the change and the checks you ran in the pull request. Link the issue if one exists.
4. Wait for a maintainer review and passing CI before merging.

By submitting a contribution, you agree to license your contribution under the project's [MIT License](LICENSE). Submit material you have the right to contribute.

## Release checklist

1. Verify the tests and demo from a clean checkout and confirm CI for the release commit.
2. Update [CHANGELOG.md](CHANGELOG.md) with changes and known limitations.
3. Tag the verified commit with a version such as `v0.1.0` and publish matching GitHub release notes. Label evaluation figures by evidence source.
