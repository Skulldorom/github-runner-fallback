import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.mock_api import start_server

ROOT = Path(__file__).resolve().parents[1]


def parse_output(path):
    values = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        values[key] = value
    return values


class CliTests(unittest.TestCase):
    def setUp(self):
        self.server = start_server()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = "http://127.0.0.1:%d" % self.server.server_port
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.temp_path = Path(self.temp.name)
        self.cache = self.temp_path / "decision.json"
        self.run_number = 0

    def run_cli(
        self,
        org,
        token="test-token",
        ttl="0",
        override="auto",
        args=None,
        cache=None,
        extra=None,
    ):
        self.run_number += 1
        output = self.temp_path / ("output-%d" % self.run_number)
        env = os.environ.copy()
        env.update(
            {
                "TARGET_ORG": org,
                "BILLING_TOKEN": token,
                "ALLOWANCE": "18",
                "THRESHOLD": "99",
                "GITHUB_RUNNER": "ubuntu-latest",
                "FALLBACK_RUNNER": "ubuntu-24.04",
                "CACHE_TTL": ttl,
                "CACHE_FILE": str(cache or self.cache),
                "GITHUB_OUTPUT": str(output),
                "API_URL": self.base,
                "REQUEST_BUDGET": "10",
                "OVERRIDE": override,
                "GITHUB_RUN_ID": "123",
                "GITHUB_RUN_ATTEMPT": "1",
            }
        )
        if extra:
            env.update(extra)
        process = subprocess.run(
            [sys.executable, str(ROOT / "fallback.py")] + (args or []),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        return process, parse_output(output)

    def test_below_threshold_selects_github(self):
        process, output = self.run_cli("example-below")
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual(output["runner"], "ubuntu-latest")
        self.assertEqual(output["source"], "live")
        self.assertEqual(output["reason"], "")
        self.assertEqual(output["cacheable"], "false")

    def test_above_threshold_selects_fallback(self):
        process, output = self.run_cli("example-above")
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual(output["runner"], "ubuntu-24.04")
        self.assertEqual(output["source"], "live")

    def test_public_repository_is_excluded(self):
        process, output = self.run_cli("example-public")
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual(output["runner"], "ubuntu-latest")

    def test_public_larger_runner_is_billed(self):
        process, output = self.run_cli("example-larger")
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual(output["runner"], "ubuntu-24.04")

    def test_malformed_report_selects_fallback(self):
        process, output = self.run_cli("example-malformed")
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual(output["source"], "billing-unavailable")
        self.assertEqual(output["reason"], "invalid-billing-amount")
        self.assertIn("::warning::", process.stdout)

    def test_unknown_sku_selects_fallback(self):
        process, output = self.run_cli("example-unknown")
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual(output["reason"], "unknown-sku")
        self.assertIn("Unknown Actions SKU", process.stdout)

    def test_prior_month_selects_fallback(self):
        process, output = self.run_cli("example-prior")
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual(output["reason"], "unexpected-billing-date")

    def test_empty_report_selects_github(self):
        process, output = self.run_cli("example-empty")
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual(output["runner"], "ubuntu-latest")

    def test_sandbox_usage_is_counted(self):
        process, output = self.run_cli("example-sandbox")
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual(output["runner"], "ubuntu-24.04")

    def test_visibility_failure_selects_fallback(self):
        process, output = self.run_cli("example-visibility-fail")
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual(output["reason"], "http-403")

    def test_missing_token_selects_fallback_without_requests(self):
        before = len(self.server.requests)
        process, output = self.run_cli("example-below", token="")
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual(output["runner"], "ubuntu-24.04")
        self.assertEqual(output["reason"], "missing-credentials")
        self.assertIn("Billing token not provided", process.stdout)
        self.assertEqual(len(self.server.requests), before)

    def test_manual_overrides_skip_billing(self):
        for value, expected in (
            ("github", "ubuntu-latest"),
            ("fallback", "ubuntu-24.04"),
        ):
            with self.subTest(value=value):
                before = len(self.server.requests)
                process, output = self.run_cli("example-below", override=value)
                self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
                self.assertEqual(output["runner"], expected)
                self.assertEqual(output["source"], "override")
                self.assertEqual(output["reason"], "manual-override")
                self.assertEqual(len(self.server.requests), before)

    def test_cache_hit_skips_billing(self):
        first, first_output = self.run_cli("example-below", ttl="300")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertEqual(first_output["source"], "live")
        self.assertEqual(first_output["cacheable"], "true")
        before = len(self.server.requests)
        second, second_output = self.run_cli("example-below", ttl="300")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(second_output["source"], "cache")
        self.assertEqual(second_output["runner"], "ubuntu-latest")
        self.assertEqual(len(self.server.requests), before)

    def test_json_runner_spec_is_returned(self):
        for spec in (
            '{"group": "self-hosted", "labels": ["self-hosted", "linux"]}',
            '["self-hosted", "linux", "x64"]',
        ):
            with self.subTest(spec=spec):
                process, output = self.run_cli(
                    "example-above", extra={"FALLBACK_RUNNER": spec}
                )
                self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
                self.assertEqual(json.loads(output["runner"]), json.loads(spec))

    def test_cache_write_failure_is_best_effort(self):
        blocker = self.temp_path / "blocker"
        blocker.write_text("not a directory", encoding="utf-8")
        process, output = self.run_cli(
            "example-below", ttl="300", cache=blocker / "decision.json"
        )
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual(output["source"], "live")
        self.assertEqual(output["runner"], "ubuntu-latest")
        self.assertEqual(output["cacheable"], "false")

    def test_cache_key_mode(self):
        before = len(self.server.requests)
        process, output = self.run_cli("example-below", args=["--cache-key"])
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertTrue(output["prefix"].startswith("runner-fallback-v"))
        self.assertTrue(output["key"].startswith(output["prefix"]))
        self.assertEqual(len(self.server.requests), before)

    def test_version(self):
        process, _ = self.run_cli("example-below", args=["--version"])
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertTrue(process.stdout.strip())

    def test_invalid_configuration_fails(self):
        process, output = self.run_cli("example-below", extra={"ALLOWANCE": "0"})
        self.assertEqual(process.returncode, 1)
        self.assertIn("::error::", process.stdout)
        self.assertEqual(output, {})

    def test_invalid_api_url_fails(self):
        process, output = self.run_cli(
            "example-below", extra={"API_URL": "http://evil.example.com"}
        )
        self.assertEqual(process.returncode, 1)
        self.assertIn("API_URL", process.stdout)
        self.assertEqual(output, {})

    def test_missing_output_fails(self):
        process, _ = self.run_cli(
            "example-below",
            extra={"GITHUB_OUTPUT": str(self.temp_path / "missing" / "output")},
        )
        self.assertEqual(process.returncode, 1)
        self.assertIn("Selector failure", process.stdout)

    def test_invalid_sku_json_fails(self):
        process, _ = self.run_cli(
            "example-below", args=["--cache-key"], extra={"SKU_CLASSES": "[]"}
        )
        self.assertEqual(process.returncode, 1)
        self.assertIn("SKU_CLASSES", process.stdout)

    def test_unknown_argument_fails(self):
        process, _ = self.run_cli("example-below", args=["--bogus"])
        self.assertEqual(process.returncode, 1)
        self.assertIn("unknown argument", process.stdout)


if __name__ == "__main__":
    unittest.main()
