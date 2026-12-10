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
- Deterministic unit, CLI, metadata, and integration tests, including a local
  mock billing API and downstream `runs-on` consumption.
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
- Cache entries include the full configuration identity, the UTC month, and a
  format version. Zero-effective-TTL decisions are never published.
- The action requires Python 3.9 or newer and explains the requirement when it
  is missing.
- Third-party actions are pinned by commit SHA.

### Fixed

- Public standard runner usage no longer consumes included compute.
- Larger runners in public repositories are counted, as GitHub bills them.
- Prior-month cache entries cannot be reused.
- Retry handling honors `Retry-After` and rate-limit resets within a shared
  overall request budget.
- Malformed, oversized, redirecting, or slow responses select the fallback
  runner instead of producing an unsafe decision.

### Security

- No credentials or billing rows are written to the cache.
- Redirects are rejected, response bodies are bounded, and API roots are
  validated.
- The documented credential model recommends a dedicated billing manager and
  warns that the billing endpoint's classic PAT scope is not read-only.
