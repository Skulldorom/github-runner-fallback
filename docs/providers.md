# Runner providers

The action is provider-neutral: `fallback-runner` is passed to `runs-on`
unchanged after validation. Use the exact label or runner group your provider
documents.

## Blacksmith

Blacksmith publishes runner labels such as:

| Label | Architecture |
| --- | --- |
| `blacksmith-2vcpu-ubuntu-2404` | AMD64 |
| `blacksmith-4vcpu-ubuntu-2404` | AMD64 |
| `blacksmith-2vcpu-ubuntu-2404-arm` | ARM64 |
| `blacksmith-4vcpu-ubuntu-2404-arm` | ARM64 |
| `blacksmith-2vcpu-windows-2025` | Windows AMD64 |
| `blacksmith-6vcpu-macos-latest` | macOS |

Use a small Blacksmith runner for the selector and the size you need for
downstream jobs. The selector must remain available after the GitHub allowance
is exhausted. A GitHub-hosted selector would queue at that point.

## Zipline

Zipline publishes runner labels such as:

| Label | Architecture |
| --- | --- |
| `zipline-2vcpu` | AMD64 |
| `zipline-4vcpu` | AMD64 |
| `zipline-8vcpu` | AMD64 |
| `zipline-4vcpu-ubuntu-2604` | AMD64 |

Sizes go up to 64 vCPU. The default image is Ubuntu 24.04, and
`-ubuntu-2604` at the end of a label selects Ubuntu 26.04. See the
[full label table](https://zipline.fast/docs/sizes). There are no ARM64,
Windows, or macOS runners, so those jobs need another fallback.

## GitHub-hosted larger runners

If your organization uses GitHub Team or Enterprise Cloud, larger runners draw
from included compute. They are billed in public repositories, so the action
counts them there. Example labels include `ubuntu-latest-4-cores`,
`ubuntu-latest-8-cores`, Windows larger runners, and macOS large/xlarge labels.

You can use a larger runner as the fallback for CPU-heavy jobs, but it is still
a GitHub-hosted runner. Once included compute is exhausted, larger-runner jobs
are billed rather than queued; the action does not treat them as a free
fallback.

## Self-hosted runners

Self-hosted runners are free and do not consume included compute. Use a JSON
object when you need a runner group:

```yaml
fallback-runner: '{"group": "build runners", "labels": ["self-hosted", "linux", "x64"]}'
```

Downstream jobs must convert the JSON with `fromJSON`:

```yaml
runs-on: ${{ fromJSON(needs.select-runner.outputs.runner) }}
```

Self-hosted runners are not automatically isolated. If untrusted fork pull
requests can reach them, follow GitHub's guidance on self-hosted runner security
and keep credentials and sensitive data off those runners.

## Other providers

Any provider that registers GitHub Actions runners works. Set
`fallback-runner` to its documented label. Verify the label exists before
enabling the threshold; otherwise downstream jobs queue indefinitely.

## Choosing the selector runner

- Prefer a small always-on runner from the fallback provider, or a dedicated
  self-hosted runner with Python 3.9+ and `bash`.
- Do not run the selector on a GitHub-hosted runner if you depend on fallback
  after the allowance is exhausted.
- Do not check out or execute untrusted code in the selector job while the
  billing token is in scope.
- Keep the selector's fallback cost in mind: it runs on every workflow, even on
  cache hits, and that cost is outside GitHub's included compute.

## Cost ownership

The action controls when GitHub-hosted compute is used; it does not control
fallback provider billing. Set budgets and concurrency limits with the provider
and with GitHub spending limits independently. A 99% threshold is not a hard
cap.
