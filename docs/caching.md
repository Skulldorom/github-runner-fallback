# Decision cache

The cache avoids a billing request when a recent decision is still safe. It is
an optimization, not a quota reservation and not a security boundary.

## What is stored

The cache file contains exactly six fields:

```json
{
  "config": "<sha256 of the decision identity>",
  "fallback": false,
  "month": "2026-12",
  "observed": 1765368000.0,
  "ttl": 300,
  "version": 4
}
```

It never stores the billing token, visibility token, raw billing rows, gross or
net amounts, organization names, repository names, workflow names, or runner
provider credentials.

## Identity

The configuration hash covers:

- Cache format version.
- Organization login (lowercased).
- UTC month.
- Included compute amount.
- Threshold.
- Configured TTL.
- `github-runner` value.
- `fallback-runner` value.
- Effective SKU class map, sorted.
- Override mode.
- API root.

Changing any of these produces a different prefix, so an old decision cannot be
reused after a configuration change. The month is also stored separately and
checked on read, so a decision from the previous billing cycle is rejected even
if the prefix somehow matched.

The billing and visibility tokens are deliberately excluded from the identity
and are never stored or hashed. They do not change the decision for a given
organization and configuration. Public repository visibility is public data, so
a different visibility token reads the same listing. If a token cannot read the
listing, the decision fails closed to fallback rather than reusing a cache
entry.

The cache key has the form:

```text
runner-fallback-v4-<config-prefix>-<YYYY-MM>-<run-id>-<attempt>-<pid>-<time-ns>
```

The action restores with the configuration prefix and saves under the unique
observation key. Entries are immutable; a new observation produces a new cache
entry. GitHub evicts old entries according to its cache policy.

## Adaptive TTL

The configured `cache-ttl` is a maximum. The effective TTL is shortened when
usage is close to the switch point so a stale "use GitHub" decision does not
survive across the threshold.

For threshold `T` and configured TTL `M`:

| Usage | Effective TTL |
| --- | --- |
| `>= T` | `M` |
| `>= min(98, T - 1)` and `< T` | `0` (always refresh) |
| `>= min(90, T - 5)` and below the previous band | `min(M, 60)` |
| Below that | `M` |

With the default 99% threshold:

- Below 90%: use the configured maximum.
- 90% to below 98%: at most 60 seconds.
- 98% to below 99%: no cache; refresh on every run.
- At or above 99%: use the configured maximum, because fallback is already the
  correct decision.

A decision is never written with an effective TTL of zero. If a stale file was
restored and the new decision is not cacheable, the file is removed so it cannot
be republished by a later save step.

## Validation

On read, the action rejects the entry when:

- The file is missing, not a regular file, empty, or larger than 8 KiB.
- The JSON is malformed or contains non-finite numbers.
- The field set is not exactly the six expected fields.
- The version is not the current integer format version.
- The month or configuration hash does not match.
- `fallback` is not a boolean, `observed` is not a finite number, or `ttl` is
  not a positive integer within the configured maximum.
- The entry is older than the configured TTL or its recorded TTL.
- The observation time is in the future.

Writes use `tempfile.mkstemp` in the destination directory, flush and `fsync`,
then `os.replace` for atomic publication. Each write gets its own temporary
file, so two selector invocations in the same job cannot overwrite each other's
partial writes. A failed write only marks the decision as non-cacheable; it
never fails the job.

The restored decision file itself has a stable name so `actions/cache` can
restore and save it. Invocations that use different inputs have different cache
prefixes and never read each other's decision.

## Workflow integration

`actions/cache/restore` runs only when caching is enabled, a billing token is
present, and `override` is `auto`. `actions/cache/save` runs only when the
Python decision reports `cacheable: true`. Both steps are best effort.

## Trust boundary

GitHub Actions caches are scoped by repository and branch. A cache is not shared
across organizations or unrelated repositories, but any workflow that can write
the relevant cache scope can influence a later decision. The action revalidates
all fields and the configuration hash, and stores only a boolean, but it cannot
detect a cache entry written by another trusted workflow in the same scope.

Recommendations:

- Disable caching with `cache-ttl: '0'` when untrusted workflows share the
  repository and branch cache scope.
- Keep cache-writing workflows trusted.
- Treat the cache as an optimization. A poisoned or missing cache can cause an
  extra billing read or an early fallback, not a credential leak.
- Use the billing threshold and GitHub spending budgets as the real cost
  controls. The cache does not reserve quota.
