# Release and versioning

## Semantic versioning

- `MAJOR`: breaking input, output, cache-format, or behavior changes.
- `MINOR`: new inputs, outputs, SKU coverage, or backward-compatible behavior.
- `PATCH`: bug fixes, documentation, and test changes.

The action runtime version is `VERSION` in `fallback.py`. The cache format has
its own `CACHE_VERSION`; bump it whenever the cache schema or validation
semantics change, even if the user-facing version only changes by a patch.

Supported Python versions are 3.9 through 3.13. Dropping a supported Python
version is a breaking change.

## Release checklist

1. Update `VERSION` and `CACHE_VERSION` if needed.
2. Update `CHANGELOG.md` with user-visible changes and security notes.
3. Run:
   ```bash
   python -m unittest discover -s tests -t . -v
   ruff check .
   ruff format --check .
   actionlint
   ```
4. Run the test suite on Python 3.9 and 3.13 at minimum.
5. Confirm the integration workflow passes and consumes both selected runner
   labels.
6. Merge to `main`.
7. Create an annotated tag such as `v1.2.3` on the merge commit.
8. Create a GitHub release with the changelog section and the full commit SHA.
9. Move the major tag (`v1`) only after the release commit passes CI.
10. Announce credential, migration, or cache-format changes explicitly.

## Immutability

Tags are mutable; commits are not. Consumers should pin the action to a
reviewed commit SHA for maximum supply-chain safety. Release notes should state
the exact commit SHA so consumers can verify what a tag points to.

## Compatibility policy

- Existing inputs and outputs remain valid in a major version.
- New inputs have safe defaults and do not change existing behavior.
- New SKUs are added in minor releases when they are documented by GitHub.
- Unknown SKUs continue to fail closed.
- A cache-format change must not reuse decisions from the old format. Bump
  `CACHE_VERSION` and document the change.
- Security fixes may be backported to the latest minor release when feasible.

## Publishing

This repository does not publish a package or container. A release consists of
a Git tag, a GitHub release, and the action metadata at that commit. Do not
publish a release, move a major tag, or create production credentials without
maintainer approval.

## Adoption checklist for consumers

- [ ] Pin the action to a reviewed commit or release tag.
- [ ] Store a classic billing PAT in an encrypted secret.
- [ ] Run the selector on a fallback-safe runner.
- [ ] Keep the selector job free of untrusted pull request code.
- [ ] Verify the fallback label exists before enabling the threshold.
- [ ] Start with the default 99% threshold or lower it for concurrency.
- [ ] Set independent GitHub and provider spending budgets.
- [ ] Test `override: github` and `override: fallback`.
- [ ] Test a fork pull request without secrets if you accept them.
- [ ] Review the billing report for unknown SKUs and public repository usage.
- [ ] Decide whether cache poisoning risk requires `cache-ttl: '0'`.
- [ ] Remove any old scheduled switcher and variable-write token.
