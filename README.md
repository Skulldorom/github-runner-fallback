# GitHub Runner Fallback

[![CI](https://github.com/Skulldorom/github-runner-fallback/actions/workflows/ci.yml/badge.svg)](https://github.com/Skulldorom/github-runner-fallback/actions/workflows/ci.yml)
[![Integration](https://github.com/Skulldorom/github-runner-fallback/actions/workflows/integration.yml/badge.svg)](https://github.com/Skulldorom/github-runner-fallback/actions/workflows/integration.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.9-3.13](https://img.shields.io/badge/python-3.9--3.13-blue.svg)](https://www.python.org/)

Use GitHub's included Actions compute first, then switch jobs to a fallback
provider automatically. The decision is made on demand by a small, auditable
composite action; there is no database, server, scheduled workflow, or
organization-variable write token.

The selector reads the organization's enhanced billing usage report, sums the
list-price cost of eligible compute in the current UTC billing month, and
compares it with the included compute amount for your plan. At or above the
threshold it outputs your fallback runner. At the start of the next UTC billing
cycle the included amount is available again and jobs return to GitHub-hosted
runners.

## Quick start

1. Install your fallback provider and make sure GitHub can reach it.
2. Create a classic personal access token for an organization owner or billing
   manager. Fine-grained tokens are not accepted by the billing endpoint. Store
   it as `BILLING_TOKEN` in an environment or repository secret.
3. Run the selector on a runner that stays available after the GitHub
   allowance is exhausted, such as Blacksmith or a small self-hosted runner.
4. Consume the `runner` output from downstream jobs.

```yaml
name: CI

on:
  push:
  pull_request:

permissions:
  contents: read

jobs:
  select-runner:
    runs-on: blacksmith-2vcpu-ubuntu-2404
    outputs:
      runner: ${{ steps.select.outputs.runner }}
    steps:
      - id: select
        uses: Skulldorom/github-runner-fallback@REPLACE_WITH_REVIEWED_COMMIT
        timeout-minutes: 8
        with:
          organization: ${{ github.repository_owner }}
          billing-token: ${{ secrets.BILLING_TOKEN }}
          included-compute: '18'
          fallback-runner: blacksmith-4vcpu-ubuntu-2404

  test:
    needs: select-runner
    runs-on: ${{ needs.select-runner.outputs.runner }}
    steps:
      - uses: actions/checkout@34e114876b0b11c390a56381ad16ebd13914f8d5 # v4.3.1
      - run: make test
```

Pin the action to a reviewed commit or release tag. The selector job must not
check out or execute untrusted pull request code while `billing-token` is in
scope. See [examples/](examples/) for complete workflows.

## Inputs

| Input | Required | Default | Description |
| --- | --- | --- | --- |
| `organization` | yes | | Organization whose enhanced billing report is read. |
| `billing-token` | no | empty | Classic PAT for an owner or billing manager. Empty selects fallback without a request. |
| `visibility-token` | no | empty | Optional token for listing public repositories. Defaults to `billing-token`. |
| `included-compute` | yes | | Monthly included compute in USD: `12`, `18`, or `300` for standard plans. |
| `threshold` | no | `99` | Percentage of included compute at which to select fallback. |
| `github-runner` | no | `ubuntu-latest` | Primary runner label or `runs-on` JSON value. |
| `fallback-runner` | yes | | Fallback runner label or `runs-on` JSON value. |
| `cache-ttl` | no | `300` | Maximum decision cache lifetime in seconds, `0`-`3600`. |
| `sku-classes` | no | empty | JSON overrides mapping SKUs to `included`, `public-free`, or `excluded`. |
| `override` | no | `auto` | `auto`, `github`, or `fallback`. Overrides skip billing and cache. |
| `timeout-seconds` | no | `60` | Total request budget for billing and visibility calls, `10`-`300`. |
| `api-url` | no | empty | API root for GHES or testing. HTTPS required except loopback HTTP. Must equal the exact `GITHUB_API_URL` root or `https://api.github.com`; credentials are never sent elsewhere. |

See [docs/configuration.md](docs/configuration.md) for validation rules, runner
specifications, and override behavior.

## Outputs

| Output | Description |
| --- | --- |
| `runner` | Selected runner label or `runs-on` JSON value. |
| `source` | `live`, `cache`, `override`, or `billing-unavailable`. |
| `reason` | Safe reason code when billing is unavailable, such as `missing-credentials` or `http-401`. |
| `cacheable` | `true` when a live decision was written to the local cache file. |

## How selection works

- The billing report is read with `GET /organizations/{org}/settings/billing/usage`
  for the current UTC year and month.
- `grossAmount` is the list-price cost GitHub applies to included compute.
  `discountAmount` also covers free public-repository and self-hosted usage, so
  amounts alone cannot identify public rows.
- Standard GitHub-hosted runner SKUs are free in public repositories. Their rows
  are counted only when the repository is private, internal, or cannot be
  resolved conservatively.
- Larger runners, GPU runners, and sandbox compute draw from included compute.
  Larger runners are billed in public repositories, so they are never treated as
  public-free.
- Storage, cache storage, custom image storage, snapshots, and self-hosted
  runners do not consume included compute.
- Unknown Actions or Sandbox SKUs fail closed to the fallback runner. Add an
  explicit `sku-classes` mapping after verifying the SKU against your bill. The
  legacy `paid` class is an alias for `excluded`, preserving the behavior of
  older releases; use `included` explicitly for SKUs that draw from the included
  amount.
- Missing or invalid credentials, timeouts, malformed responses, redirects,
  paginated billing reports, and unknown SKUs all select fallback with a warning
  rather than failing the job.
- An empty report is treated as zero usage. The REST report has no completeness
  marker, so compare with the GitHub billing UI during rollout.
- Visibility is read at decision time. A repository that became public
  mid-month can have earlier private usage undercounted. Use
  `override: fallback` for the rest of the month after such a change.

The default threshold of 99% is a switch point, not a hard cap. Concurrent or
queued jobs can overshoot it. See [docs/billing.md](docs/billing.md) for the
billing model and [docs/troubleshooting.md](docs/troubleshooting.md) for
operational guidance.

## Cache

The action caches only a boolean decision, its observation timestamp, the
effective TTL, the UTC month, the cache format version, and a configuration
hash. It never stores tokens, raw billing rows, organization names, or
repository names.

- Cache identity includes the action version, organization, UTC month,
  included compute, threshold, TTL, both runner specifications, SKU classes,
  override mode, and API root.
- Entries from a previous month are rejected.
- Restore and save are best effort. A cache miss only costs one billing read.
- Near the threshold the effective TTL is shortened; a zero-TTL decision is
  never published.
- GitHub Actions caches are scoped by repository and branch and are not a
  trusted security boundary. Disable caching where untrusted workflows can
  poison a relevant cache, or use `cache-ttl: '0'`.

See [docs/caching.md](docs/caching.md) for the adaptive TTL bands and threat
model.

## Credentials

The enhanced billing endpoint requires a classic PAT. The current billing
tutorial states that fine-grained PATs are unsupported, even though the REST
metadata lists a fine-grained permission. The documented scope is broader than
read-only billing access, so least privilege is limited by GitHub's API.

Use a dedicated billing-manager machine account, restrict who can edit
workflows that receive the secret, rotate the token, and keep the
credential-bearing selector isolated from untrusted code. See
[SECURITY.md](SECURITY.md) and [docs/configuration.md](docs/configuration.md).

## Examples

- [Basic fallback](examples/basic-fallback.yml)
- [AMD64 and ARM64](examples/amd64-arm64.yml)
- [Shared decision across jobs](examples/shared-decision.yml)
- [Self-hosted fallback](examples/self-hosted-fallback.yml)
- [Alternative selector runner](examples/alternative-selector-runner.yml)
- [Fork pull request without credentials](examples/fork-pr-without-credentials.yml)
- [Manual override](examples/manual-override.yml)

## Documentation

- [Configuration and input/output reference](docs/configuration.md)
- [Billing model and SKU classes](docs/billing.md)
- [Decision cache and threat model](docs/caching.md)
- [Runner providers](docs/providers.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Migration from the scheduled switcher](docs/migration.md)
- [Release and versioning](docs/release.md)

## Limitations

- Billing reports can lag, and parallel or queued jobs can exhaust the remaining
  allowance between decisions. A 99% threshold is not a hard cap; use a lower
  threshold for heavy concurrency and enforce spending budgets separately.
- The selector consumes fallback compute on every workflow, including cache
  hits. A GitHub-hosted selector would queue once the GitHub allowance is
  exhausted, so the selector must run on the fallback provider.
- The action does not retry queued jobs. It only chooses the runner for jobs
  that have not started.
- Free GitHub Pages and Dependabot usage can appear as discounted rows and may
  be conservatively counted because the summarized REST report cannot isolate
  it.
- Repository visibility comes from the organization's public repository list.
  A repository that cannot be resolved is counted, which may select fallback
  earlier than necessary.
- There is no provider billing integration. Fallback provider costs are outside
  this action.
- GHES support depends on the enhanced billing endpoint being available and on
  a compatible API root.

## Requirements

- A Linux or macOS runner with `bash` and Python 3.9 or newer for the selector.
- GitHub.com or a GHES instance that exposes the enhanced billing usage
  endpoint.
- A fallback runner that is reachable and correctly labeled before enabling the
  threshold.

The runtime action uses only the Python standard library.

## Development

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -t . -v
ruff check .
ruff format --check .
actionlint
```

CI runs the test suite on Python 3.9 through 3.13, lints and formats with Ruff,
validates workflows and examples with actionlint, and runs an integration
workflow that executes the composite action against a local mock billing API
and consumes both selected runner labels in downstream jobs.

## Versioning and releases

The project follows semantic versioning. Releases are created from `main`
after CI passes. See [docs/release.md](docs/release.md) and
[CHANGELOG.md](CHANGELOG.md).

## Security

Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).
Do not open a public issue for a suspected credential or trust-boundary
problem.

## License

[MIT](LICENSE)
