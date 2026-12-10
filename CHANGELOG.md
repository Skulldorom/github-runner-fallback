# Changelog

All notable changes are documented here. This project follows
[Semantic Versioning](https://semver.org/).

## Unreleased

### Added

- Manual override with `auto`, `github`, and `fallback` modes.
- `reason` and `cacheable` outputs, plus actionable annotations.
- `visibility-token`, `api-url`, and `timeout-seconds` inputs.
- Public-repository visibility handling so standard runner usage in public
  repositories is not counted against included private compute.
- Larger-runner, GPU, sandbox, storage, and self-hosted SKU classification.
- Paginated or otherwise incomplete billing reports fail closed instead of
  summing a partial response.
- JSON array and object runner specifications for `runs-on`.
- Deterministic unit, CLI, metadata, and integration tests, including a local
  mock billing API, cache hits and failures, JSON runners, overrides, and
  downstream `runs-on` consumption.
- CI across Python 3.9-3.13, Ruff lint/format checks, actionlint, and
  Dependabot updates.
- `docs/` covering configuration, billing, caching, providers, troubleshooting,
  migration, and releases.
- Examples for basic fallback, AMD64/ARM64, shared decisions, self-hosted
  fallback, alternative selector runners, fork pull requests, and manual
  overrides.

### Changed

- Billing calculation uses `grossAmount` and validates
  `grossAmount - discountAmount == netAmount`.
- Unknown Actions SKUs now fail closed to the fallback runner.
- The legacy `paid` SKU class is a deprecated alias for `excluded`, preserving
  the behavior of older releases. Use `included` explicitly for SKUs that draw
  from included compute.
- Cache entries include the full configuration identity, the UTC month, and a
  format version. Zero-effective-TTL decisions are never published.
- The action requires Python 3.9 or newer and explains the requirement when it
  is missing.
- Third-party actions are pinned by commit SHA.

### Fixed

- Public standard runner usage no longer consumes included compute.
- Larger runners in public repositories are counted, as GitHub bills them.
- Prior-month cache entries cannot be reused.
- Retry handling never retries earlier than `Retry-After` or a rate-limit reset
  instructs, and selects fallback when the required delay exceeds the request
  budget.
- Response bodies are read against the shared wall-clock deadline, so a
  slow-streaming server cannot extend a request past the budget.
- Malformed, oversized, redirecting, paginated, or slow responses select the
  fallback runner instead of producing an unsafe decision.
- Repository names with a leading dot, including `.github`, are validated and
  matched correctly.
- Selector examples declare job-level timeouts in addition to step timeouts.

### Security

- No credentials or billing rows are written to the cache.
- Redirects are rejected, response bodies are bounded, and the billing token is
  only sent to `https://api.github.com`, the exact runner-provided
  `GITHUB_API_URL` root, or a loopback test server.
- The documented credential model recommends a dedicated billing manager and
  warns that the billing endpoint's classic PAT scope is not read-only.
