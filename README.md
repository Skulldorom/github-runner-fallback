# GitHub Runner Fallback

Use GitHub's included Actions compute first, then select a fallback runner on demand. No scheduled workflow, database, server or organization variable write token.

## Usage

Install your fallback provider and verify repository access. Create a BILLING_TOKEN secret authorized to read the target organization's enhanced billing usage. Use a trusted workflow and pin this action to a reviewed commit. See [example workflow](examples/on-demand.yml).

The selector job itself must run on a runner that remains available after GitHub's allowance is exhausted (e.g. Blacksmith). It outputs a label for downstream jobs using needs.select-runner.outputs.runner. Do not check out or execute untrusted code in the credential-bearing selector job. Fork PRs without secrets choose fallback; ensure fallback isolation and access are appropriate.

## Defaults

- Threshold: 99% (for $18 included compute, $17.82 used; 30 equivalent standard Linux minutes remain).
- Cache: maximum 300 seconds, configurable from 0 (disabled) to 3600. At the default threshold, below 90% use the configured maximum; 90–below 98% use at most 60 seconds; 98–below 99% always refresh; at/above 99% use the configured maximum. Lower custom thresholds move the short-cache bands earlier.
- UTC month rollover invalidates previous cache.
- Billing API failures and missing credentials select fallback.
- Unknown minute SKUs select fallback; supply a complete sku-classes JSON mapping to classify paid or excluded SKUs explicitly.
- Single runner labels; use separate selector calls for different architectures.

The cache stores the decision, timestamp, configuration identity and effective TTL, not tokens or raw billing totals. GitHub Actions cache is scoped by repository and branch, is not a trusted security boundary, and is not shared across organizations or repositories. Use only with trusted cache writers; disable caching where untrusted workflows can poison a relevant cache. Cache entries are immutable; unique observation keys and internal adaptive TTL checks prevent indefinite reuse. Concurrent cache misses may fetch separately. Cache is an optimization, not a quota reservation.

## Limitations

Billing reports can lag and parallel jobs may exhaust the remaining allowance. A 99% threshold is not a hard cap. Consider 90% for heavy concurrent workloads and enforce spending budgets separately. The selector consumes fallback compute on every workflow, even on cache hits. No automatic retry of queued jobs. The next successful selection below threshold returns to GitHub; downward billing corrections can also trigger this. Public standard runner usage and account-specific SKU classifications must be verified against real billing reports before enabling. No fallback-provider billing integration.

Python 3.11+ on the selector runner is required. Run tests with python3 -m unittest discover -s tests -v.

The previous scheduled variable-switcher implementation remains available in earlier Git history; remove its schedule if migrating. No production credentials are needed to test this repository.
