# Security Policy

## Supported versions

Security fixes are applied to the latest release and to `main`. Older tags are
not maintained.

## Reporting a vulnerability

Do not open a public issue for a suspected vulnerability. Report it privately
with GitHub's [private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)
for this repository, or contact the maintainer through the profile linked on
the repository page.

Include the affected commit or release, the impact, reproduction steps, and any
suggested remediation. Expect an acknowledgement within a few business days.
Please allow time for a fix and coordinated disclosure before publishing
details.

## Credential model

The action reads an organization billing report with a classic personal access
token (PAT). GitHub's enhanced billing endpoint does not accept fine-grained
PATs and its documented scope is broader than read-only billing access. Treat
the token as a sensitive organization credential:

- Use a dedicated billing-manager machine account, not a human owner account.
- Store the token as an encrypted secret, never in workflow files or logs.
- Restrict who can edit workflows that receive the secret.
- Do not run the credential-bearing selector job on untrusted pull request code.
- Rotate the token on a schedule and after any suspected exposure.
- Prefer a separate, narrower token for `visibility-token` when available.

The action never persists the token, raw billing rows, organization names, or
repository names. Only a small boolean decision and its cache identity are
written to the decision cache. The cache is an optimization, not a security
boundary: GitHub Actions caches are scoped by repository and branch and can be
written by trusted workflows in those scopes.

## Selector trust boundary

Run the selector on the fallback provider with a trusted workflow. Do not check
out or execute pull request code in the same job that receives `billing-token`.
Fork pull requests do not receive repository secrets; the action then selects
the fallback runner, so the fallback must isolate untrusted workloads.

## Handling of untrusted data

Billing and visibility responses are size-limited, type-checked, and treated as
untrusted. Redirects are rejected so credentials cannot be forwarded to another
host. API roots must use HTTPS, except loopback HTTP for local tests. Runner
labels and output values are validated before they reach `GITHUB_OUTPUT`.
