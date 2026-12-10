# Billing model

## Endpoint

The action calls:

```text
GET https://api.github.com/organizations/{org}/settings/billing/usage?year=YYYY&month=M
```

It sends:

- `Accept: application/vnd.github+json`
- `X-GitHub-Api-Version: 2022-11-28`
- `Authorization: Bearer <classic-pat>`
- A versioned `User-Agent`

`2022-11-28` is the version used by GitHub's current "Automate usage
reporting" billing tutorial. The REST metadata also advertises a newer
`2026-03-10` version; the action pins the documented billing version so a
metadata change cannot silently alter the response shape.

The `/usage/summary` endpoint is a public preview and does not provide the
per-repository names needed to distinguish public standard-runner usage.
The summarized `/usage` report used here includes an optional
`repositoryName`. GitHub's web-only detailed report adds `workflow_path`, which
is not available through this REST endpoint.

This endpoint returns one report object for the requested month; it is not
paginated. If the response carries a `Link` header with `rel="next"` or an
`X-Next-Page` header, the action treats the report as incomplete and selects
fallback instead of summing a partial page. Pagination is only allowed for the
separate public-repository listing.

## Response schema

The response contains `usageItems[]`. Each row includes:

| Field | Use |
| --- | --- |
| `date` | Must be in the current UTC billing month and not in the future. |
| `product` | Only `Actions` and `Sandbox` rows are considered for compute. |
| `sku` | Classified as `included`, `public-free`, or `excluded`. |
| `quantity` | Validated as a finite non-negative amount. Not used for the sum. |
| `unitType` | Actions compute rows must use minutes. |
| `pricePerUnit` | Validated. Not used to infer visibility. |
| `grossAmount` | List-price cost. This is the amount summed against included compute. |
| `discountAmount` | Includes included-quota, public-repository, and self-hosted discounts. |
| `netAmount` | Amount billed after discounts. |
| `organizationName` | Must match the requested organization. |
| `repositoryName` | Optional; used only for public-free visibility lookup. |

Every row that is counted must satisfy:

```text
grossAmount >= 0
discountAmount >= 0
netAmount >= 0
grossAmount - discountAmount == netAmount   (within $0.01 rounding)
```

Rows with missing or contradictory amounts fail closed to fallback. The action
does not use `netAmount` to decide public versus private, because a public
standard-runner row and an included private row can both have a zero net amount.

## Empty and incomplete reports

An absent `usageItems` field, a non-list value, a non-object row, or a missing
required field is treated as an incomplete response and selects fallback. An
empty `usageItems` list is treated as genuine zero usage for the month.

The REST report has no completeness marker, so the action cannot distinguish a
truly empty month from a truncated or partially generated report that still
looks well-formed. A new organization with no usage and a report that silently
lost rows both appear as an empty list. Run the selector with `override:
fallback` if you suspect the report is incomplete, and compare against the
GitHub billing UI during rollout.

## Included compute

Included compute is a monthly monetary allowance, not a minute count. GitHub
applies each product's rate and deducts the calculated cost from the same
allowance. Standard GitHub-hosted runners for private or internal repositories
and cloud sandbox compute/memory draw from it on all plans. Larger runners draw
from it on Team and Enterprise Cloud.

The allowance resets at the start of the billing cycle, which is the first day
of the UTC calendar month at `00:00:00 UTC`. The action therefore uses the UTC
date for the report filter, cache month, and row validation.

Standard GitHub-hosted runners in public repositories and self-hosted runners
are free independently and do not reduce included compute. Larger runners are
billed for public repositories, so they are never treated as public-free.

## SKU classes

The built-in map covers documented standard, larger, GPU, macOS, storage, and
sandbox SKUs. Names are normalized by lowercasing and replacing runs outside
`a-z0-9` with `_`, so `Actions Linux 4-core` and `actions_linux_4_core` match.

### Public-free

Standard runner SKUs, including Linux, Windows, macOS, ARM, and slim variants.
They count only for private/internal repositories. If `repositoryName` is
missing or the repository cannot be resolved as public, the row is counted
conservatively.

### Included

Larger runners, GPU runners, macOS large runners, and sandbox compute/memory.
Larger-runner aliases without the `actions_` prefix, such as `linux_4_core` and
`macos_l`, are accepted because pricing tables use those spellings.

### Excluded

Artifact storage, cache storage, custom image storage, sandbox snapshots, and
self-hosted runners. They have separate allowances or are free.

The legacy `paid` class is accepted as an alias for `excluded` to preserve the
behavior of older releases, which never counted `paid` rows. Use `included`
explicitly for a SKU that draws from the included amount.

### Unknown SKUs

Unknown Actions or Sandbox SKUs fail closed: the action selects fallback and
warns. Add the SKU to `sku-classes` only after verifying how GitHub bills it.
Never map an unknown SKU to `excluded` merely to keep using GitHub-hosted
runners.

## Public repository visibility

Only `public-free` rows with a non-empty `repositoryName` need a visibility
lookup. The action lists:

```text
GET /orgs/{org}/repos?type=public&per_page=100&page=N
```

Only repositories returned by that listing are treated as public. Anything else
is counted. Pagination is capped at 50 pages (5,000 public repositories); a
larger result fails closed. A failed listing selects fallback rather than
assuming a repository is public.

This listing is public data, but a token avoids the low anonymous rate limit.
Use `visibility-token` when you want a separate, narrower credential.

### Visibility changes during the month

The listing reflects current visibility, not the visibility on each billing
row's date. GitHub does not expose historical repository visibility through the
REST API. The resulting errors are asymmetric:

- Public now, private earlier in the month: earlier private usage is skipped as
  if it were free. This can under-count included compute and delay fallback.
- Private now, public earlier: earlier free usage is counted. This over-counts
  and may select fallback early.
- Renamed, transferred, or deleted repositories may not match the current
  listing, so their rows are counted even if the usage was free.

The action counts anything it cannot prove public, which prevents the rename,
transfer, and deletion cases from under-counting. It cannot prevent the
private-to-public case. If a repository's visibility changes mid-month, use
`override: fallback` for the rest of the month, or disable the decision cache
so the next run reads fresh data. Treat the selector as a conservative budget
guard, not an authoritative bill.

## Conservative cases

The action selects fallback when it cannot prove that usage is free or below the
threshold. This includes:

- Missing or rejected credentials.
- Unknown SKUs.
- Missing organization, date, unit, or amount fields.
- Rows from another month or the future.
- Visibility lookup failures or oversized listings.
- Malformed, oversized, redirected, or slow responses.

Free GitHub Pages and Dependabot usage can appear as discounted rows in the
summarized report. The REST report cannot isolate it from included private
compute, so it may be counted. Treat that as a conservative overcount, not as
incorrect billing logic.

## Official references

- [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
- [REST API endpoints for billing](https://docs.github.com/en/rest/billing)
- [Automating usage reporting](https://docs.github.com/en/billing/tutorials/automate-usage-reporting)
- [Choosing the runner for a job](https://docs.github.com/en/actions/how-tos/write-workflows/choose-where-workflows-run/choose-the-runner-for-a-job)
