# GitHub Runner Fallback

Use GitHub's included Actions compute first, then switch to a runner of your choice. Return to GitHub when the monthly allowance renews.

No server, database, Docker, external dependencies or fallback provider billing API required.

## Setup

1. Install the fallback runner provider in the target organization and verify its runner labels and repository access.
2. Create selected-repository organization Actions variables (e.g. CI_RUNNER), initialized to ubuntu-latest. Ensure no repository or environment variable shadows them.
3. Copy config.example.json and customize the organization, allowance, SKU classification and runner labels. Remove the ARM64 route if unused. Verify current plan and SKU rates. GitHub Team's $18 included compute is equivalent to 3,000 standard $0.006 Linux minutes; other runner types differ.
4. In a trusted management repository outside the exhausted billing scope, copy fallback.py and examples/fallback.yml (the latter to .github/workflows/fallback.yml). Public standard runners are generally free; protect the management branch and secrets and do not run this workflow on pull requests.
5. Create Actions secrets BILLING_TOKEN (classic PAT authorized for enhanced organization billing usage; verify required scopes in GitHub's docs), VARIABLES_TOKEN (separate token authorized for organization Variables read/write), and FALLBACK_CONFIG (complete JSON configuration). Never commit these or actual organization information to a public repository.
6. Run the workflow manually in dry-run mode. Verify the proposed decisions privately. Set repository variable FALLBACK_APPLY to true only when ready.
7. Change participating workflows to:

```yaml
runs-on: ${{ vars.CI_RUNNER }}
```

Keep release/deployment jobs on appropriate trusted runners. Do not use a persistent self-hosted fallback for untrusted code. Labels are single strings, not arrays or groups.

## Local usage

Python 3.11+; no installation required.

```sh
python3 -m unittest discover -s tests -v
python3 fallback.py --config config.json
python3 fallback.py --config config.json --apply
```

Supply the two tokens securely in the environment. Dry-run still reads existing variables to check ownership. The script never creates a variable or changes its visibility. It refuses unexpected existing values.

## How it works

Each run queries the current UTC calendar month's enhanced billing usage, sums gross Actions minute charges for explicitly classified included SKUs, and chooses GitHub below the threshold (90% by default) or the fallback at/above it. On renewal the next successful poll below threshold selects GitHub again. Multiple organizations and independent architecture labels are supported with credentials authorized for all configured organizations.

## Limitations

- Billing reports lag, and empty or incomplete upstream reports can undercount; this is a simple threshold switch, not real-time accounting or a hard spending cap. It does not persist a monthly latch, so a downward correction can cause an early switch back. Configure a generous buffer and provider-side budgets.
- Unknown minute SKUs, unexpected billing dates and API failures are errors; the affected organization is skipped or may be partially updated if a later write fails. Existing selectors remain in effect on read failure.
- The scheduler runs every 15 minutes by default, may be delayed by GitHub and must remain runnable independently of the target organization's allowance.
- Only newly evaluated jobs use updated variables. No automatic retry or migration of queued jobs.
- Fallback availability and spending are managed by the provider, not this script. Public standard-runner billing treatment and the enhanced billing response must be checked against real account reports before enabling.
- Only one trusted writer should manage these variables. Rechecking before PATCH reduces but does not eliminate races; no atomic multi-variable update.
- This initial implementation requires live API validation before production use. No live credentials or private organization details are included.

Official docs: [billing usage](https://docs.github.com/en/rest/billing/usage), [organization variables](https://docs.github.com/en/rest/actions/variables).
