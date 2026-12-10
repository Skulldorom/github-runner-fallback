# Contributing

Thanks for improving GitHub Runner Fallback. The action is intentionally small,
dependency-free at runtime, and easy to audit.

## Development requirements

- Python 3.9 or newer.
- `bash` for the composite action steps.
- Optional: `actionlint` 1.7.12 for workflow validation.

Install the pinned development tools:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

## Checks

Run the same checks as CI:

```bash
python -m unittest discover -s tests -t . -v
ruff check .
ruff format --check .
actionlint
```

The test suite has no network dependency. `tests/mock_api.py` provides a local
HTTP server and `tests/fixtures/` contains sanitized billing reports. CLI tests
start the mock on a loopback port, so only Python's standard library is needed
at runtime.

To run the integration workflow locally on a Linux machine with Docker, use a
GitHub Actions runner image, or push a branch and let the hosted workflow run.
The integration workflow does not need repository secrets.

## Pull requests

- Keep the runtime Python dependency-free. Development-only tools belong in
  `requirements-dev.txt`.
- Add or update tests for behavior changes. Billing classification, cache
  validation, and fallback behavior are security-sensitive.
- Pin third-party actions by full commit SHA.
- Do not include credentials, organization names, repository names, raw
  billing exports, customer data, or private infrastructure details.
- Update `README.md`, `docs/`, and `CHANGELOG.md` when behavior or inputs change.
- Keep workflow files under `.github/workflows/` read-only by default.

## Reporting security issues

Follow [SECURITY.md](SECURITY.md). Do not disclose a vulnerability in a pull
request or public issue.

## Release process

1. Update `VERSION` in `fallback.py`, the cache version if the cache format
   changes, and `CHANGELOG.md`.
2. Run the full test, lint, and actionlint suite on the oldest and newest
   supported Python versions.
3. Merge to `main` and create an annotated semantic-version tag.
4. Move the major-version tag only after the release commit has passed CI.
5. Announce the release notes and any credential or migration changes.
