# Configuration reference

## Inputs

### `organization` (required)

GitHub organization login whose billing report is read. It must match
`[A-Za-z0-9][A-Za-z0-9-]{0,38}`. The billing response is also required to name
the same organization; a mismatch selects fallback.

### `billing-token` (optional)

Classic PAT for an organization owner or billing manager. The action sends it
only to the configured API root in an `Authorization` header. It is never
written to the cache or printed. An empty value selects the fallback runner
with `source: billing-unavailable` and `reason: missing-credentials`.

The enhanced billing endpoint does not accept fine-grained PATs, despite the
fine-grained permission listed in the REST metadata. Use a dedicated billing
manager account and treat the token as a sensitive organization credential.

### `visibility-token` (optional)

Token used to list public repositories. Defaults to `billing-token`. Public
repository metadata is readable anonymously but is rate limited. A separate
token with only public repository read access is preferable when available.

### `included-compute` (required)

Monthly included compute in USD. GitHub currently provides `$12` on Free,
`$18` on Pro and Team, and `$300` on Enterprise Cloud. The value must be a
finite positive decimal amount. Set it to the amount shown in your GitHub
billing settings, not a converted minute count.

### `threshold` (optional, default `99`)

Percentage of included compute at which fallback is selected. For `$18` and a
99% threshold, fallback starts at `$17.82` of counted usage. The comparison is
`used * 100 >= included * threshold`, so exactly reaching the threshold selects
fallback.

The threshold is a warning and switch point, not a hard cap. Concurrent jobs,
billing lag, and queued jobs can overshoot it. Lower the threshold for heavy
concurrency.

### `github-runner` (optional, default `ubuntu-latest`)

Primary runner label or `runs-on` value. Accepts the same forms as
`fallback-runner`. It must differ from `fallback-runner`.

### `fallback-runner` (required)

Fallback runner label or `runs-on` value. Accepts:

- A single label: `blacksmith-4vcpu-ubuntu-2404`
- A JSON array: `["self-hosted", "linux", "x64"]`
- A JSON object with `group` and/or `labels`:
  `{"group": "build runners", "labels": ["self-hosted", "linux"]}`

Labels must be non-empty and may contain letters, digits, and `_ . : / + -`.
Runner group names may also contain spaces. Quotes and newlines are rejected.
JSON values are re-serialized before they reach `GITHUB_OUTPUT`.

Downstream jobs that receive a JSON array or object must use `fromJSON`:

```yaml
runs-on: ${{ fromJSON(needs.select-runner.outputs.runner) }}
```

### `cache-ttl` (optional, default `300`)

Maximum decision cache lifetime in seconds, from `0` to `3600`. `0` disables
restore and save. The effective lifetime is reduced near the threshold as
described in [caching.md](caching.md). A live decision with an effective TTL of
zero is never written, and a restored stale entry is removed.

### `sku-classes` (optional, default empty)

JSON object mapping normalized SKU names to one of:

- `included`: consumes included compute. Used for Actions compute and sandbox
  compute/memory.
- `public-free`: consumes included compute only for private or internal
  repositories. Used for standard GitHub-hosted runners.
- `excluded`: does not consume included compute. Used for storage, snapshots,
  and self-hosted runners.

Example:

```yaml
sku-classes: |
  {
    "actions_linux": "public-free",
    "actions_linux_4_core": "included",
    "actions_storage": "excluded",
    "actions_future_runner": "included"
  }
```

Overrides are merged with the built-in map. Keys are normalized by lowercasing
and replacing runs of characters outside `a-z0-9` with `_`. Conflicting aliases
are rejected. Unknown SKUs not listed in the map fail closed to fallback.

`paid` is accepted only as a deprecated alias for `excluded`. Older releases
accepted `paid` but never counted it toward included compute. Mapping it to
`included` now would silently change accounting, so it keeps its legacy meaning.
Sites that used `paid` for a SKU that does draw from included compute must
change the value to `included`. Sites that meant "not included compute" can
change it to `excluded`.

### `override` (optional, default `auto`)

- `auto`: read billing, possibly use the cache, and select normally.
- `github`: force `github-runner`. Skips billing, cache restore, and cache save.
- `fallback`: force `fallback-runner`. Skips billing, cache restore, and cache
  save.

Overrides are intended for incident response and canary testing. They produce
`source: override` and `reason: manual-override`.

### `timeout-seconds` (optional, default `60`)

Total time budget for all billing and visibility requests in one decision,
from `10` to `300` seconds. The budget is shared across retries and pagination,
so a slow visibility listing cannot extend the run indefinitely. Response
bodies are read in bounded chunks and checked against the same deadline, so a
server that trickles bytes cannot keep a request alive past the budget. Each
individual socket read still uses the smaller of a 15-second timeout and the
remaining budget. Composite action steps cannot declare `timeout-minutes`; set
it on the selector job or on the step that calls this action.

### `api-url` (optional, default empty)

API root. Empty uses `GITHUB_API_URL` when set, otherwise
`https://api.github.com`. HTTPS is required. Loopback HTTP
(`localhost`, `127.0.0.1`, `::1`) is accepted for tests. Credentials, query
strings, fragments, and `..` path segments are rejected.

The billing token is only sent to a trusted root: `https://api.github.com`, the
exact root in the runner-provided `GITHUB_API_URL`, or a loopback test server.
A different host, port, or path fails before a request is made, so a
misconfigured or attacker-controlled `api-url` cannot receive credentials. For
GHES, leave this empty or set it to the same root the runner already exposes in
`GITHUB_API_URL`.

## Outputs

| Output | Values | Meaning |
| --- | --- | --- |
| `runner` | Validated label or JSON | The value to pass to `runs-on`. |
| `source` | `live`, `cache`, `override`, `billing-unavailable` | Where the decision came from. |
| `reason` | Empty or a safe code | Why billing was unavailable or why an override applied. |
| `cacheable` | `true` or `false` | Whether a live decision was written to the local cache file. |

Reason codes include:

- `missing-credentials`
- `invalid-credentials`
- `http-401`, `http-403`, `http-404`, `http-5xx`
- `network-error`
- `request-timeout`
- `malformed-response`
- `response-too-large`
- `unexpected-redirect`
- `invalid-billing-amount`
- `unexpected-billing-date`
- `unexpected-organization`
- `unexpected-unit-type`
- `unknown-sku`, `invalid-sku`
- `repository-visibility-unavailable`
- `repository-visibility-too-large`
- `manual-override`

The action emits a GitHub warning annotation when billing is unavailable and a
notice annotation for a manual override.

## Exit behavior

Invalid user configuration exits non-zero with an actionable `::error::`
annotation, for example an invalid organization, included amount, threshold,
runner specification, API root, timeout, or SKU map. Operational billing
failures do not fail the job; they select fallback and warn. This keeps CI
running when GitHub billing is temporarily unavailable.

## Environment

The composite action maps inputs to environment variables for the dependency-
free Python entry point. If you invoke `fallback.py` directly, the supported
variables are `TARGET_ORG`, `BILLING_TOKEN`, `VISIBILITY_TOKEN`, `ALLOWANCE`,
`THRESHOLD`, `GITHUB_RUNNER`, `FALLBACK_RUNNER`, `CACHE_TTL`, `CACHE_FILE`,
`SKU_CLASSES`, `OVERRIDE`, `REQUEST_BUDGET`, `API_URL`, `GITHUB_OUTPUT`,
`GITHUB_RUN_ID`, and `GITHUB_RUN_ATTEMPT`. Use `--cache-key` to print the cache
prefix and observation key, and `--version` to print the runtime version.
