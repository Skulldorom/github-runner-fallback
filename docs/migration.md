# Migration guide

This guide covers migration from the earlier scheduled variable-switcher
implementation in this repository's Git history. That design flipped an
organization variable on a schedule and required a write-capable token and a
scheduled workflow.

## What changed

| Scheduled switcher | On-demand selector |
| --- | --- |
| Scheduled workflow wrote an organization variable. | Each workflow selects a runner on demand. |
| Required `admin:org` or variable write access. | Reads billing with a classic PAT. |
| Could stay on the wrong side of the threshold for a whole interval. | Re-evaluates per workflow, with an optional short cache. |
| No dependency on GitHub billing data. | Reads the enhanced billing usage report. |
| Fallback was selected by a precomputed variable. | Fallback is selected from current usage and public visibility. |

The new action never writes organization variables and does not need a
schedule. The trade-off is that it reads billing on a cache miss and needs a
fallback-safe selector runner.

## Migration steps

1. Keep the old scheduled workflow until the new selector has been validated.
2. Create the `BILLING_TOKEN` secret with a classic PAT for an organization
   owner or billing manager. Use a dedicated machine account if possible.
3. Add the new selector job on a fallback-safe runner. Start with
   `override: fallback` or a very low threshold to verify downstream jobs.
4. Set `included-compute` to the amount for your plan (`12`, `18`, or `300` by
   default) and keep the default 99% threshold until you have observed real
   usage.
5. Change downstream jobs to
   `runs-on: ${{ needs.select-runner.outputs.runner }}`.
6. Run both designs in parallel for at least one billing cycle. Compare
   `source` and `reason` outputs with the expected switch point.
7. Remove the scheduled workflow and revoke any organization-variable write
   token that is no longer needed.
8. Delete or ignore the old organization variable so nobody assumes it still
   controls runner selection.

## Behavior differences to plan for

- The selector runs on every workflow, including cache hits, and consumes
  fallback compute. Size the selector runner accordingly.
- A 99% threshold is a warning and switch point, not a hard cap. The old
  switcher may have used a different threshold or a fixed schedule.
- Billing reports can lag. The new action may switch later than a schedule that
  used a conservative estimate.
- Standard GitHub-hosted runners in public repositories are free and are
  excluded through a visibility lookup. The old design may not have needed
  repository visibility.
- Unknown SKUs fail closed to fallback. Add a `sku-classes` override after
  verifying the SKU.
- Cache entries are scoped to the repository and branch and expire quickly near
  the threshold.

## Rollback

Set `override: github` or `override: fallback` to pin the decision while you
investigate. To roll back completely, restore the previous workflow and variable
from Git history, then revoke the new billing token if it is no longer needed.
Overrides do not require billing access, so they are also useful during a
credential incident.

## Testing without production credentials

Use `override` for workflow wiring, or run the test suite and integration
workflow in this repository. The integration workflow starts a local mock API
and does not require repository secrets. Do not create production credentials
or modify consuming repositories without approval.
