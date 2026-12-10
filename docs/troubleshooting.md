# Troubleshooting

Start with the selector job log. It prints a warning or notice annotation and
the `source` and `reason` outputs explain the decision.

## The action selected fallback unexpectedly

Check `source` and `reason` on the selector step:

- `missing-credentials`: `billing-token` was empty. Fork pull requests do not
  receive repository secrets, so fallback is expected.
- `http-401` or `http-403`: the token is invalid, expired, lacks organization
  access, or is a fine-grained token. Use a classic PAT for an owner or billing
  manager.
- `network-error` or `request-timeout`: GitHub's API was unreachable or slower
  than `timeout-seconds`. Increase the budget or check the runner's network.
- `unknown-sku` or `invalid-sku`: the billing report contains an Actions or
  Sandbox SKU that the action does not classify. Verify the SKU and add it to
  `sku-classes`.
- `invalid-billing-amount`, `unexpected-billing-date`,
  `unexpected-organization`, or `unexpected-unit-type`: the report did not match
  the expected schema. Keep the job on fallback and report the issue with the
  reason code. Do not paste raw billing rows containing private data.
- `repository-visibility-unavailable` or `repository-visibility-too-large`: the
  public repository listing failed unexpectedly or exceeded 5,000 entries. An
  HTTP failure from the listing is reported as its `http-*` code. Check the
  visibility token and the organization's public repository count.
- `unexpected-redirect`, `response-too-large`, or `unexpected-pagination`: the
  API returned an unexpected response. The billing report must be a single
  complete object; a `Link` or `X-Next-Page` continuation indicator selects
  fallback instead of summing a partial report. Check proxies and the `api-url`
  value.

## The selector job is queued

The selector must run somewhere that remains available when GitHub's included
compute is exhausted. A GitHub-hosted selector queues once the allowance is
gone. Run it on Blacksmith, another fallback provider, or a small self-hosted
runner. The selector consumes fallback compute on every workflow, including
cache hits; size the fallback plan accordingly.

## GitHub-hosted jobs start even though usage looks high

The 99% threshold is a warning and switch point, not a hard cap. Billing data
can lag, and concurrent or queued jobs can consume the remainder between
decisions. Use a lower threshold, reduce concurrent large jobs, and set a
GitHub spending budget as a separate control.

## Jobs do not return to GitHub after the month changes

Included compute resets at `00:00:00 UTC` on the first day of the billing cycle.
The action uses the UTC month; a local timezone can appear to reset earlier or
later. Clear any cached decision with `cache-ttl: '0'` for one run or wait for
the maximum TTL. Entries from the previous month are rejected automatically.

## The cache never saves

- `cache-ttl` is `0`.
- `billing-token` is empty.
- `override` is not `auto`.
- The effective TTL is zero because usage is 98% to below 99% of the default
  threshold.
- The cache service is unavailable or the save step failed. Cache steps are
  best effort and never fail the job.

Inspect `cacheable` on the selector step. `true` means a live decision was
written locally; it does not guarantee the cache service accepted the save.

## GitHub-hosted usage is overcounted

The summarized REST billing report cannot reliably isolate free GitHub Pages
or Dependabot usage from included private compute. It may count some free rows,
which selects fallback earlier than necessary. This is conservative by design.

Public standard-runner rows require a visibility lookup. If a repository is not
returned by the organization public repository listing, it is counted. Check
that the token can list organization repositories, and that the repository is
actually public. Renamed, transferred, deleted, or now-private repositories are
also counted, which is the safe direction.

## GitHub-hosted usage is undercounted

Visibility is read now, not historically. If a repository was private earlier
in the month and is public now, its earlier usage is skipped as if it were free.
GitHub does not expose historical visibility, so the action cannot detect this.
Use `override: fallback` for the rest of the month after a private-to-public
change, or disable the cache so the next run re-reads the report.

An empty `usageItems` list is treated as genuine zero usage. The REST report has
no completeness marker, so compare with the GitHub billing UI during rollout if
you suspect the report is incomplete.

## A larger runner in a public repository is counted

That is correct. Larger runners are billed for public repositories even though
standard GitHub-hosted runners are free there. GPU runners and sandbox compute
also draw from included compute.

## GHES

Set `api-url` to the GHES API root, for example
`https://ghe.example.com/api/v3`. It must match the host in the runner-provided
`GITHUB_API_URL`; the token is never sent to any other host. Leaving `api-url`
empty uses `GITHUB_API_URL` directly. HTTPS is required. The enhanced billing
endpoint and the expected schema must be available on that instance; otherwise
the action fails closed to fallback. Use `visibility-token` if the billing token
cannot list public repositories.

## Emergency override

Set `override: fallback` to stop reading billing immediately, or
`override: github` to force GitHub-hosted runners regardless of usage. Overrides
skip billing and cache. Remove the override after the incident.

## Validation errors

Configuration errors exit non-zero with an `::error::` annotation. Common causes:

- `organization` contains spaces or invalid characters.
- `included-compute` is not a positive decimal.
- `threshold` is not greater than 0 and at most 100.
- `cache-ttl` is outside 0-3600.
- `timeout-seconds` is outside 10-300.
- `github-runner` and `fallback-runner` are identical.
- A runner label contains quotes, newlines, spaces, or unsupported characters.
- `sku-classes` is not a JSON object or uses an unknown class.
- `api-url` uses HTTP on a non-loopback host, or names a host other than
  `api.github.com`, the runner-provided `GITHUB_API_URL` host, or a loopback
  test server.

Fix the input rather than relying on fallback; invalid configuration is a
deployment error, not a billing outage.
