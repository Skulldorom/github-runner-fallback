import copy
import datetime as dt
import email.message
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
from decimal import Decimal
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fallback

NOW = dt.datetime(2026, 12, 10, 12, 0, tzinfo=dt.timezone.utc)
TODAY = NOW.date()
ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def row(
    sku="actions_linux",
    gross="1",
    discount=None,
    net=None,
    repo="example-org/private",
    date="2026-12-10",
    product="Actions",
    unit="minutes",
    org="example-org",
    quantity="100",
    price="0.006",
):
    gross = Decimal(str(gross))
    discount = gross if discount is None else Decimal(str(discount))
    net = max(Decimal(0), gross - discount) if net is None else Decimal(str(net))
    value = {
        "date": date,
        "product": product,
        "sku": sku,
        "quantity": quantity,
        "unitType": unit,
        "pricePerUnit": price,
        "grossAmount": gross,
        "discountAmount": discount,
        "netAmount": net,
    }
    if org is not None:
        value["organizationName"] = org
    if repo is not None:
        value["repositoryName"] = repo
    return value


def report(*rows):
    return {"usageItems": list(rows)}


def load_fixture(name):
    with (FIXTURES / name).open("r", encoding="utf-8") as handle:
        return json.load(handle)


class FakeResponse:
    def __init__(self, body=b"{}", status=200, headers=None):
        self.body = body if isinstance(body, bytes) else body.encode("utf-8")
        self.status = status
        self.headers = headers or email.message.Message()
        self._offset = 0

    def read(self, amount=-1):
        if amount is None or amount < 0:
            chunk = self.body[self._offset :]
        else:
            chunk = self.body[self._offset : self._offset + amount]
        self._offset += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0
        self.requests = []

    def open(self, request, timeout=None):
        self.calls += 1
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def http_error(code, headers=None):
    return urllib.error.HTTPError(
        "https://api.github.com/test",
        code,
        "error",
        headers or email.message.Message(),
        None,
    )


class EnvMixin(unittest.TestCase):
    def setUp(self):
        self.env_patch = mock.patch.dict(
            os.environ, {"API_URL": "https://api.github.com"}, clear=False
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)


class AmountTests(unittest.TestCase):
    def test_accepts_numbers_and_decimal_strings(self):
        self.assertEqual(fallback.amount(1), Decimal(1))
        self.assertEqual(fallback.amount("0.1"), Decimal("0.1"))
        self.assertEqual(fallback.amount(Decimal("2.5")), Decimal("2.5"))
        self.assertEqual(fallback.amount(" 3 "), Decimal(3))

    def test_rejects_invalid_values(self):
        for value in (True, False, None, "", " ", "NaN", "Infinity", "-1", 1e13):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    fallback.amount(value)
        with self.assertRaises(ValueError):
            fallback.amount([1])
        with self.assertRaises(ValueError):
            fallback.amount({})

    def test_rejects_overlong_string(self):
        with self.assertRaises(ValueError):
            fallback.amount("1" * 65)


class SelectionTests(unittest.TestCase):
    def test_threshold_boundaries(self):
        self.assertFalse(fallback.select("17.819999", 18, 99))
        self.assertTrue(fallback.select("17.82", 18, 99))
        self.assertTrue(fallback.select(18, 18, 99))
        self.assertFalse(fallback.select(0, 18, 99))

    def test_decimal_threshold(self):
        self.assertFalse(fallback.select("17.80", 18, "98.94"))
        self.assertTrue(fallback.select("17.81", 18, "98.94"))

    def test_rejects_bad_allowance_and_threshold(self):
        for used, allowance, threshold in (
            (0, 0, 99),
            (0, 18, 0),
            (0, 18, 101),
            (-1, 18, 99),
        ):
            with self.subTest(allowance=allowance, threshold=threshold):
                with self.assertRaises(ValueError):
                    fallback.select(used, allowance, threshold)


class AdaptiveTTLTests(unittest.TestCase):
    def test_default_threshold_bands(self):
        for used, expected in (
            ("16.19", 300),
            ("16.20", 60),
            ("17.00", 60),
            ("17.63", 60),
            ("17.64", 0),
            ("17.81", 0),
            ("17.82", 300),
            ("18.00", 300),
        ):
            with self.subTest(used=used):
                self.assertEqual(fallback.adaptive_ttl(used, 18, 99, 300), expected)

    def test_custom_thresholds(self):
        self.assertEqual(fallback.adaptive_ttl("17.00", 18, 95, 300), 0)
        self.assertEqual(fallback.adaptive_ttl("16.20", 18, 90, 300), 300)
        self.assertEqual(fallback.adaptive_ttl("16.19", 18, 90, 300), 0)
        self.assertEqual(fallback.adaptive_ttl("15.30", 18, 90, 300), 60)
        self.assertEqual(fallback.adaptive_ttl("0.10", 18, 1, 300), 0)
        self.assertEqual(fallback.adaptive_ttl("18.00", 18, 100, 300), 300)

    def test_short_ttl_is_not_extended(self):
        self.assertEqual(fallback.adaptive_ttl("16.20", 18, 99, 20), 20)
        self.assertEqual(fallback.adaptive_ttl("16.19", 18, 95, 20), 20)
        self.assertEqual(fallback.adaptive_ttl("17.00", 18, 95, 20), 0)
        self.assertEqual(fallback.adaptive_ttl("17.82", 18, 99, 20), 20)

    def test_disabled_and_invalid(self):
        self.assertEqual(fallback.adaptive_ttl("18.00", 18, 99, 0), 0)
        for ttl in (-1, 3601, 1.5, True):
            with self.subTest(ttl=ttl):
                with self.assertRaises(ValueError):
                    fallback.adaptive_ttl("1", 18, 99, ttl)
        with self.assertRaises(ValueError):
            fallback.adaptive_ttl("1", 0, 99, 300)


class RunnerSpecTests(unittest.TestCase):
    def test_single_label(self):
        self.assertEqual(fallback.runner_spec("ubuntu-latest"), "ubuntu-latest")
        self.assertEqual(
            fallback.runner_spec("blacksmith-4vcpu-ubuntu-2404-arm"),
            "blacksmith-4vcpu-ubuntu-2404-arm",
        )

    def test_array(self):
        self.assertEqual(
            fallback.runner_spec('["self-hosted", "linux", "x64"]'),
            '["self-hosted","linux","x64"]',
        )

    def test_object(self):
        self.assertEqual(
            fallback.runner_spec(
                '{"group": "build runners", "labels": ["self-hosted", "linux"]}'
            ),
            '{"group":"build runners","labels":["self-hosted","linux"]}',
        )
        self.assertEqual(
            fallback.runner_spec('{"labels": "ubuntu-latest"}'),
            '{"labels":"ubuntu-latest"}',
        )
        self.assertEqual(
            fallback.runner_spec('{"group": "build runners"}'),
            '{"group":"build runners"}',
        )

    def test_allowed_characters(self):
        self.assertEqual(
            fallback.runner_spec("self-hosted_linux.2:x/y+z"),
            "self-hosted_linux.2:x/y+z",
        )

    def test_invalid_values(self):
        values = [
            "",
            " ",
            "bad label",
            "ubuntu\nlatest",
            "ubuntu\rlatest",
            "[1]",
            '[""]',
            "[]",
            '{"foo": "bar"}',
            '{"labels": []}',
            '{"labels": 1}',
            '{"group": ""}',
            '{"group": "bad\\n"}',
            "[not json",
            "{not json",
            "bad@label",
            "a" * 130,
        ]
        for value in values:
            with self.subTest(value=value):
                with self.assertRaises(fallback.ConfigurationError):
                    fallback.runner_spec(value)

    def test_non_string_and_too_long(self):
        with self.assertRaises(fallback.ConfigurationError):
            fallback.runner_spec(1)
        with self.assertRaises(fallback.ConfigurationError):
            fallback.runner_spec("a" * 2049)


class SkuClassTests(unittest.TestCase):
    def setUp(self):
        self.classes = fallback.sku_classes()

    def test_standard_runners_are_public_free(self):
        for sku in (
            "actions_linux",
            "actions_linux_slim",
            "actions_linux_arm",
            "actions_windows",
            "actions_windows_arm",
            "actions_macos",
            "Actions Linux",
            "Actions Windows ARM",
        ):
            with self.subTest(sku=sku):
                self.assertEqual(
                    fallback.classify_sku(sku, self.classes),
                    fallback.CLASS_PUBLIC_FREE,
                )

    def test_larger_runners_are_included(self):
        for sku in (
            "actions_linux_4_core",
            "actions_linux_2_core_advanced",
            "actions_linux_4_core_gpu",
            "actions_windows_4_core",
            "actions_macos_l",
            "actions_macos_xl",
            "Actions Linux 4-core",
            "Linux 4-core",
            "macOS 12-core",
            "actions_linux_4_core_arm64",
            "actions_linux_2_core_arm64",
            "Actions Windows 2-core",
        ):
            with self.subTest(sku=sku):
                self.assertEqual(
                    fallback.classify_sku(sku, self.classes),
                    fallback.CLASS_INCLUDED,
                )

    def test_storage_and_snapshots_are_excluded(self):
        for sku in (
            "actions_storage",
            "actions_cache_storage",
            "actions_custom_image_storage",
            "actions_self_hosted",
            "sandbox_snapshot",
        ):
            with self.subTest(sku=sku):
                self.assertEqual(
                    fallback.classify_sku(sku, self.classes),
                    fallback.CLASS_EXCLUDED,
                )

    def test_sandbox_compute_is_included(self):
        self.assertEqual(
            fallback.classify_sku("sandbox_linux", self.classes),
            fallback.CLASS_INCLUDED,
        )
        self.assertEqual(
            fallback.classify_sku("sandbox_memory", self.classes),
            fallback.CLASS_INCLUDED,
        )

    def test_unknown_and_invalid_skus(self):
        with self.assertRaises(fallback.UnknownSKUError):
            fallback.classify_sku("actions_brand_new", self.classes)
        with self.assertRaises(fallback.UnknownSKUError):
            fallback.classify_sku("!!!", self.classes)

    def test_overrides(self):
        classes = fallback.sku_classes(
            {
                "actions_brand_new": "included",
                "actions_linux_4_core": "excluded",
                "actions_windows": "included",
                "actions_linux": "paid",
            }
        )
        self.assertEqual(
            fallback.classify_sku("actions_brand_new", classes),
            fallback.CLASS_INCLUDED,
        )
        self.assertEqual(
            fallback.classify_sku("actions_linux_4_core", classes),
            fallback.CLASS_EXCLUDED,
        )
        self.assertEqual(
            fallback.classify_sku("actions_windows", classes),
            fallback.CLASS_INCLUDED,
        )
        self.assertEqual(
            fallback.classify_sku("actions_linux", classes),
            fallback.CLASS_EXCLUDED,
        )

    def test_paid_alias_preserves_legacy_excluded_semantics(self):
        # Older releases accepted `paid` but never counted it. Mapping it to
        # `included` would silently change accounting, so it stays excluded.
        classes = fallback.sku_classes({"actions_brand_new": "paid"})
        self.assertEqual(
            fallback.classify_sku("actions_brand_new", classes),
            fallback.CLASS_EXCLUDED,
        )

    def test_invalid_overrides(self):
        for value in (
            {"x": "unknown"},
            {"x": 1},
            {"": "included"},
            ["x"],
            {"x": "included", "X": "excluded"},
        ):
            with self.subTest(value=value):
                with self.assertRaises(fallback.ConfigurationError):
                    fallback.sku_classes(value)
        too_many = {"sku_%d" % i: "included" for i in range(1001)}
        with self.assertRaises(fallback.ConfigurationError):
            fallback.sku_classes(too_many)

    def test_normalisation(self):
        self.assertEqual(
            fallback.normalize_sku("Actions Linux 2-core (arm64)"),
            "actions_linux_2_core_arm64",
        )
        self.assertEqual(fallback.normalize_sku("actions/linux"), "actions_linux")
        for value in ("", "!!!", "a" * 129, None, 1):
            with self.subTest(value=value):
                with self.assertRaises(fallback.BillingError):
                    fallback.normalize_sku(value)


class BillingTests(unittest.TestCase):
    def test_valid_row(self):
        self.assertEqual(
            fallback.used_compute(
                report(row(gross="1.25")), TODAY, expected_organization="example-org"
            ),
            Decimal("1.25"),
        )

    def test_non_actions_product_is_ignored_without_other_fields(self):
        self.assertEqual(
            fallback.used_compute({"usageItems": [{"product": "Packages"}]}, TODAY),
            0,
        )

    def test_sandbox_compute_is_counted(self):
        self.assertEqual(
            fallback.used_compute(
                report(
                    row(
                        product="Sandbox",
                        sku="sandbox_linux",
                        gross="20",
                        repo=None,
                    )
                ),
                TODAY,
            ),
            Decimal("20"),
        )

    def test_storage_is_ignored(self):
        self.assertEqual(
            fallback.used_compute(
                report(
                    row(
                        sku="actions_cache_storage",
                        gross="99",
                        unit="GB-hours",
                        repo=None,
                    )
                ),
                TODAY,
            ),
            0,
        )

    def test_public_standard_runner_is_excluded(self):
        value = fallback.used_compute(
            report(
                row(gross="9", repo="example-org/private"),
                row(gross="60", repo="example-org/public"),
            ),
            TODAY,
            public_repositories={"example-org/public", "public"},
        )
        self.assertEqual(value, Decimal("9"))

    def test_public_larger_runner_is_not_excluded(self):
        value = fallback.used_compute(
            report(
                row(
                    sku="actions_linux_4_core",
                    gross="24",
                    repo="example-org/public",
                )
            ),
            TODAY,
            public_repositories={"example-org/public"},
        )
        self.assertEqual(value, Decimal("24"))

    def test_missing_repository_is_counted(self):
        self.assertEqual(
            fallback.used_compute(report(row(gross="3", repo=None)), TODAY),
            Decimal("3"),
        )

    def test_invalid_repository_name(self):
        for value in (1, "bad repo", "a" * 250, ".", "..", "example-org/.."):
            with self.subTest(value=value):
                with self.assertRaises(fallback.BillingError):
                    fallback.used_compute(report(row(repo=value)), TODAY)

    def test_dot_prefixed_repository_names(self):
        for value in (".github", "example-org/.github", "example-org/repo.js"):
            with self.subTest(value=value):
                self.assertEqual(fallback._repo_key(value), value.lower())
        value = fallback.used_compute(
            report(row(gross="60", repo="example-org/.github")),
            TODAY,
            public_repositories={"example-org/.github"},
        )
        self.assertEqual(value, Decimal(0))

    def test_unknown_sku(self):
        with self.assertRaises(fallback.UnknownSKUError):
            fallback.used_compute(report(row(sku="actions_future")), TODAY)

    def test_empty_classes_does_not_restore_defaults(self):
        with self.assertRaises(fallback.UnknownSKUError):
            fallback.used_compute(report(row()), TODAY, classes={})

    def test_organization_mismatch_and_missing(self):
        with self.assertRaises(fallback.BillingError):
            fallback.used_compute(
                report(row(org="other-org")),
                TODAY,
                expected_organization="example-org",
            )
        with self.assertRaises(fallback.BillingError):
            fallback.used_compute(report(row(org=None)), TODAY)

    def test_prior_future_and_invalid_dates(self):
        for value in ("2026-11-30", "2026-12-11", "not-a-date"):
            with self.subTest(value=value):
                with self.assertRaises(fallback.BillingError):
                    fallback.used_compute(report(row(date=value)), TODAY)

    def test_wrong_unit_type_for_actions(self):
        with self.assertRaises(fallback.BillingError):
            fallback.used_compute(
                report(row(unit="GB-hours", sku="actions_linux")), TODAY
            )

    def test_invalid_amounts(self):
        missing_gross = row(gross="1")
        missing_gross.pop("grossAmount")
        cases = [
            row(quantity=True),
            row(quantity="NaN"),
            row(price=-1),
            missing_gross,
            row(gross="10", discount="11"),
            row(gross="10", discount="0", net="11"),
            row(gross="10", discount="2", net="7"),
        ]
        for value in cases:
            with self.subTest(value=value):
                with self.assertRaises(fallback.BillingError):
                    fallback.used_compute(report(value), TODAY)

    def test_malformed_reports(self):
        for value in ({}, {"usageItems": "x"}, {"usageItems": [None]}):
            with self.subTest(value=value):
                with self.assertRaises(fallback.BillingError):
                    fallback.used_compute(value, TODAY)
        with self.assertRaises(fallback.BillingError):
            fallback.used_compute({"usageItems": [None] * 100001}, TODAY)

    def test_empty_report_is_zero(self):
        self.assertEqual(fallback.used_compute(report(), TODAY), 0)

    def test_public_repositories_accepts_a_list(self):
        self.assertEqual(
            fallback.used_compute(
                report(row(gross="5", repo="example-org/public")),
                TODAY,
                public_repositories=["example-org/public"],
            ),
            0,
        )


class PublicRepositoryTests(unittest.TestCase):
    def test_lists_names(self):
        calls = []

        def api(token, path, budget=None, allow_pagination=False):
            calls.append((token, path, budget))
            return [
                {
                    "name": "public-repo",
                    "full_name": "example-org/public-repo",
                    "private": False,
                }
            ]

        names = fallback.public_repositories("example-org", "token", api=api)
        self.assertIn("public-repo", names)
        self.assertIn("example-org/public-repo", names)
        self.assertEqual(calls[0][0], "token")
        self.assertIn("type=public", calls[0][1])

    def test_pagination(self):
        pages = [
            [
                {
                    "name": "repo-%d" % i,
                    "full_name": "example-org/repo-%d" % i,
                    "private": False,
                }
                for i in range(100)
            ],
            [],
        ]

        def api(token, path, budget=None, allow_pagination=False):
            return pages.pop(0)

        names = fallback.public_repositories("example-org", api=api)
        self.assertIn("repo-0", names)
        self.assertIn("example-org/repo-99", names)

    def test_page_cap(self):
        page = [
            {
                "name": "repo-%d" % i,
                "full_name": "example-org/repo-%d" % i,
                "private": False,
            }
            for i in range(100)
        ]

        def api(token, path, budget=None, allow_pagination=False):
            return copy.deepcopy(page)

        with self.assertRaises(fallback.BillingError) as caught:
            fallback.public_repositories("example-org", api=api, max_pages=1)
        self.assertEqual(caught.exception.reason, "repository-visibility-too-large")

    def test_malformed_items(self):
        values = [
            {"name": "repo", "full_name": "other/repo", "private": False},
            {"name": "repo", "full_name": "example-org/other", "private": False},
            {"name": "repo", "full_name": "example-org/repo", "private": True},
            {"name": "repo", "private": False},
            {"full_name": "example-org/repo", "private": False},
            {"name": 1, "full_name": "example-org/repo", "private": False},
        ]
        for value in values:
            with self.subTest(value=value):
                with self.assertRaises(fallback.BillingError):
                    fallback.public_repositories(
                        "example-org", api=lambda *a, _value=value, **k: [_value]
                    )

    def test_non_list_and_api_failures(self):
        with self.assertRaises(fallback.BillingError):
            fallback.public_repositories("example-org", api=lambda *a, **k: {})
        with self.assertRaises(fallback.BillingError) as caught:
            fallback.public_repositories(
                "example-org", api=lambda *a, **k: (_ for _ in ()).throw(RuntimeError())
            )
        self.assertEqual(caught.exception.reason, "repository-visibility-unavailable")
        with self.assertRaises(fallback.BillingError) as caught:
            fallback.public_repositories(
                "example-org",
                api=lambda *a, **k: (_ for _ in ()).throw(
                    fallback.BillingError("http-403")
                ),
            )
        self.assertEqual(caught.exception.reason, "http-403")


class RequestTests(EnvMixin):
    def test_success_and_decimal_parsing(self):
        opener = FakeOpener([FakeResponse(b'{"value": 1.25}')])
        result = fallback.request(
            "token",
            "/test",
            budget=10,
            opener=opener,
            sleep=lambda _: None,
        )
        self.assertEqual(result["value"], Decimal("1.25"))
        self.assertEqual(opener.calls, 1)
        self.assertEqual(opener.requests[0].get_header("Authorization"), "Bearer token")
        self.assertEqual(
            opener.requests[0].get_header("X-github-api-version", "2022-11-28"),
            "2022-11-28",
        )

    def test_explicit_root_overrides_environment(self):
        opener = FakeOpener([FakeResponse(b'{"ok": true}')])
        with mock.patch.dict(
            os.environ, {"GITHUB_API_URL": "https://ghe.example.com/api/v3"}
        ):
            fallback.request(
                "token",
                "/test",
                budget=10,
                opener=opener,
                root="https://ghe.example.com/api/v3",
            )
        self.assertEqual(
            opener.requests[0].full_url, "https://ghe.example.com/api/v3/test"
        )

    def test_untrusted_root_is_rejected_before_sending_credentials(self):
        opener = FakeOpener([])
        with self.assertRaises(fallback.ConfigurationError):
            fallback.request(
                "token",
                "/test",
                budget=10,
                opener=opener,
                root="https://attacker.example.com/api/v3",
            )
        self.assertEqual(opener.calls, 0)

    def test_explicit_root_is_validated(self):
        for root in ("http://evil.example.com", "https://user:pass@example.com"):
            with self.subTest(root=root):
                with self.assertRaises(fallback.ConfigurationError):
                    fallback.request("token", "/test", budget=10, root=root)

    def test_retries_transient_status(self):
        sleeps = []
        opener = FakeOpener([http_error(500), FakeResponse(b'{"ok": true}')])
        result = fallback.request(
            "",
            "/test",
            budget=10,
            opener=opener,
            sleep=sleeps.append,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(opener.calls, 2)
        self.assertEqual(sleeps, [1])

    def test_honours_retry_after(self):
        headers = email.message.Message()
        headers["Retry-After"] = "2"
        sleeps = []
        opener = FakeOpener([http_error(429, headers), FakeResponse()])
        fallback.request(
            "",
            "/test",
            budget=10,
            opener=opener,
            sleep=sleeps.append,
        )
        self.assertEqual(sleeps, [2])

    def test_honours_rate_limit_reset(self):
        headers = email.message.Message()
        headers["X-RateLimit-Remaining"] = "0"
        headers["X-RateLimit-Reset"] = str(int(time.time()) + 3)
        sleeps = []
        opener = FakeOpener([http_error(403, headers), FakeResponse()])
        fallback.request(
            "",
            "/test",
            budget=10,
            opener=opener,
            sleep=sleeps.append,
        )
        self.assertEqual(len(sleeps), 1)
        self.assertGreaterEqual(sleeps[0], 1)
        self.assertLessEqual(sleeps[0], 3)

    def test_rejects_paginated_billing_response(self):
        headers = email.message.Message()
        headers["Link"] = '<https://api.github.com/x?page=2>; rel="next"'
        opener = FakeOpener([FakeResponse(headers=headers)])
        with self.assertRaises(fallback.BillingError) as caught:
            fallback.request("", "/test", budget=10, opener=opener)
        self.assertEqual(caught.exception.reason, "unexpected-pagination")

    def test_allows_pagination_when_requested(self):
        headers = email.message.Message()
        headers["Link"] = '<https://api.github.com/x?page=2>; rel="next"'
        opener = FakeOpener([FakeResponse(b"[]", headers=headers)])
        self.assertEqual(
            fallback.request(
                "", "/test", budget=10, opener=opener, allow_pagination=True
            ),
            [],
        )

    def test_retry_after_beyond_budget_fails_closed(self):
        headers = email.message.Message()
        headers["Retry-After"] = "120"
        sleeps = []
        opener = FakeOpener([http_error(429, headers), FakeResponse()])
        with self.assertRaises(fallback.BillingError) as caught:
            fallback.request("", "/test", budget=5, opener=opener, sleep=sleeps.append)
        self.assertEqual(caught.exception.reason, "request-timeout")
        self.assertEqual(sleeps, [])

    def test_invalid_retry_after_does_not_retry_early(self):
        headers = email.message.Message()
        headers["Retry-After"] = "not-a-delay"
        sleeps = []
        opener = FakeOpener([http_error(429, headers), FakeResponse()])
        with self.assertRaises(fallback.BillingError) as caught:
            fallback.request("", "/test", budget=5, opener=opener, sleep=sleeps.append)
        self.assertEqual(caught.exception.reason, "request-timeout")
        self.assertEqual(sleeps, [])

    def test_body_read_respects_deadline(self):
        clock = [0.0]

        class SlowResponse(FakeResponse):
            def read(self, amount=-1):
                clock[0] += 4
                return super().read(amount)

        body = b"{" + b'"x": 1, ' * 20000 + b'"y": 2}'
        opener = FakeOpener([SlowResponse(body=body)])
        with self.assertRaises(fallback.BillingError) as caught:
            fallback.request(
                "", "/test", budget=5, opener=opener, clock=lambda: clock[0]
            )
        self.assertEqual(caught.exception.reason, "request-timeout")

    def test_rate_limit_reset_beyond_budget_fails_closed(self):
        headers = email.message.Message()
        headers["X-RateLimit-Remaining"] = "0"
        headers["X-RateLimit-Reset"] = str(int(time.time()) + 120)
        sleeps = []
        opener = FakeOpener([http_error(403, headers), FakeResponse()])
        with self.assertRaises(fallback.BillingError) as caught:
            fallback.request("", "/test", budget=5, opener=opener, sleep=sleeps.append)
        self.assertEqual(caught.exception.reason, "request-timeout")
        self.assertEqual(sleeps, [])

    def test_plain_403_is_not_retried(self):
        opener = FakeOpener([http_error(403)])
        with self.assertRaises(fallback.BillingError) as caught:
            fallback.request("", "/test", budget=10, opener=opener)
        self.assertEqual(caught.exception.reason, "http-403")
        self.assertEqual(opener.calls, 1)

    def test_permanent_statuses_are_not_retried(self):
        for status in (400, 401, 404, 410, 422):
            with self.subTest(status=status):
                opener = FakeOpener([http_error(status)])
                with self.assertRaises(fallback.BillingError) as caught:
                    fallback.request("", "/test", budget=10, opener=opener)
                self.assertEqual(caught.exception.reason, "http-%d" % status)
                self.assertEqual(opener.calls, 1)

    def test_network_retries_then_fails(self):
        sleeps = []
        failure = urllib.error.URLError("x")
        opener = FakeOpener([failure, failure, failure])
        with self.assertRaises(fallback.BillingError) as caught:
            fallback.request(
                "",
                "/test",
                budget=10,
                opener=opener,
                sleep=sleeps.append,
            )
        self.assertEqual(caught.exception.reason, "network-error")
        self.assertEqual(sleeps, [1, 2])

    def test_budget_exhaustion(self):
        opener = FakeOpener([urllib.error.URLError("x")])
        with self.assertRaises(fallback.BillingError) as caught:
            fallback.request(
                "",
                "/test",
                budget=0.001,
                opener=opener,
                sleep=lambda _: None,
            )
        self.assertEqual(caught.exception.reason, "request-timeout")

    def test_response_too_large_by_header(self):
        headers = email.message.Message()
        headers["Content-Length"] = str(fallback.MAX_RESPONSE_BYTES + 1)
        opener = FakeOpener([FakeResponse(headers=headers)])
        with self.assertRaises(fallback.BillingError) as caught:
            fallback.request("", "/test", budget=10, opener=opener)
        self.assertEqual(caught.exception.reason, "response-too-large")

    def test_response_too_large_by_body(self):
        body = b"x" * (fallback.MAX_RESPONSE_BYTES + 1)
        opener = FakeOpener([FakeResponse(body=body)])
        with self.assertRaises(fallback.BillingError) as caught:
            fallback.request("", "/test", budget=10, opener=opener)
        self.assertEqual(caught.exception.reason, "response-too-large")

    def test_empty_and_malformed_json(self):
        for body, reason in (
            (b"", "empty-response"),
            (b"not json", "malformed-response"),
            (b'{"value": NaN}', "malformed-response"),
            (b'{"value": Infinity}', "malformed-response"),
        ):
            with self.subTest(body=body):
                opener = FakeOpener([FakeResponse(body=body)])
                with self.assertRaises(fallback.BillingError) as caught:
                    fallback.request("", "/test", budget=10, opener=opener)
                self.assertEqual(caught.exception.reason, reason)

    def test_unexpected_status(self):
        opener = FakeOpener([FakeResponse(status=201)])
        with self.assertRaises(fallback.BillingError) as caught:
            fallback.request("", "/test", budget=10, opener=opener)
        self.assertEqual(caught.exception.reason, "http-201")

    def test_invalid_arguments(self):
        for path in ("", "test", "/bad path", "/x\n"):
            with self.subTest(path=path):
                with self.assertRaises(fallback.BillingError):
                    fallback.request("", path)
        for token in ("bad\n", "bad\r", "tökén", "x" * 4097):
            with self.subTest(token=token):
                with self.assertRaises(fallback.BillingError):
                    fallback.request(token, "/test")
        for kwargs in (
            {"max_attempts": 0},
            {"max_attempts": 11},
            {"timeout": 0},
            {"timeout": float("inf")},
            {"budget": 0},
            {"budget": -1},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(fallback.BillingError):
                    fallback.request("", "/test", **kwargs)

    def test_redirect_handler(self):
        with self.assertRaises(fallback.BillingError) as caught:
            fallback.NoRedirect().redirect_request(None, None, None, None, None, None)
        self.assertEqual(caught.exception.reason, "unexpected-redirect")

    def test_deadline(self):
        clock = [0.0]
        deadline = fallback.Deadline(10, clock=lambda: clock[0])
        self.assertEqual(deadline.remaining(), 10)
        clock[0] = 4
        self.assertEqual(deadline.remaining(), 6)
        clock[0] = 20
        self.assertEqual(deadline.remaining(), 0)
        for value in (0, -1, float("nan"), True, "1"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    fallback.Deadline(value)


class ApiRootTests(unittest.TestCase):
    def test_defaults_and_overrides(self):
        self.assertEqual(fallback.api_root({}), "https://api.github.com")
        self.assertEqual(
            fallback.api_root({"GITHUB_API_URL": "https://ghe.example.com/api/v3"}),
            "https://ghe.example.com/api/v3",
        )
        self.assertEqual(
            fallback.api_root(
                {
                    "API_URL": "https://ghe.example.com/api/v3/",
                    "GITHUB_API_URL": "https://ghe.example.com/api/v3",
                }
            ),
            "https://ghe.example.com/api/v3",
        )
        with self.assertRaises(fallback.ConfigurationError):
            fallback.api_root({"API_URL": "https://ghe.example.com/api/v3/"})
        for value in (
            "https://ghe.example.com:8443/api/v3",
            "https://ghe.example.com/api/v3/extra",
            "https://ghe.example.com/other",
        ):
            with self.subTest(value=value):
                with self.assertRaises(fallback.ConfigurationError):
                    fallback.api_root(
                        {
                            "API_URL": value,
                            "GITHUB_API_URL": "https://ghe.example.com/api/v3",
                        }
                    )
        self.assertEqual(
            fallback.api_root({"API_URL": "http://127.0.0.1:8765"}),
            "http://127.0.0.1:8765",
        )
        self.assertEqual(
            fallback.api_root({"API_URL": "http://localhost:8765"}),
            "http://localhost:8765",
        )

    def test_rejects_unsafe_values(self):
        for value in (
            "http://evil.example.com",
            "ftp://api.github.com",
            "https://user:pass@api.github.com",
            "https://api.github.com?x=1",
            "https://api.github.com#x",
            "https://api.github.com/../x",
            "not a url",
            "https://api.github.com\n",
        ):
            with self.subTest(value=value):
                with self.assertRaises(fallback.ConfigurationError):
                    fallback.api_root({"API_URL": value})


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "decision.json"
        self.classes = fallback.sku_classes()
        self.identity = fallback.cache_identity(
            "example-org",
            "2026-12",
            "18",
            "99",
            300,
            "ubuntu-latest",
            "vendor",
            self.classes,
            "auto",
            "https://api.github.com",
        )

    def test_round_trip_and_no_sensitive_fields(self):
        self.assertTrue(fallback._write_cache(self.path, self.identity, NOW, True, 300))
        self.assertTrue(fallback._cache_is_valid(self.path, self.identity, NOW, 300))
        text = self.path.read_text(encoding="utf-8")
        cached = json.loads(text)
        self.assertEqual(set(cached), fallback._CACHE_KEYS)
        self.assertNotIn("example-org", text)
        self.assertNotIn("token", text.lower())
        self.assertNotIn("usageItems", text)
        if os.name == "posix":
            self.assertEqual(self.path.stat().st_mode & 0o077, 0)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_no_write_for_zero_ttl(self):
        self.assertFalse(fallback._write_cache(self.path, self.identity, NOW, True, 0))
        self.assertFalse(self.path.exists())

    def test_invalid_cached_values(self):
        self.assertTrue(fallback._write_cache(self.path, self.identity, NOW, True, 300))
        cached = json.loads(self.path.read_text(encoding="utf-8"))
        mutations = [
            ("version", 3),
            ("month", "2026-11"),
            ("config", "0" * 64),
            ("fallback", 1),
            ("ttl", 0),
            ("ttl", 301),
            ("observed", "now"),
            ("observed", float("nan")),
            ("extra", True),
        ]
        for key, value in mutations:
            with self.subTest(key=key, value=value):
                changed = dict(cached)
                changed[key] = value
                self.path.write_text(json.dumps(changed), encoding="utf-8")
                self.assertIsNone(
                    fallback._cache_is_valid(self.path, self.identity, NOW, 300)
                )

    def test_expiry_future_and_missing(self):
        self.assertIsNone(fallback._cache_is_valid(self.path, self.identity, NOW, 300))
        self.assertTrue(fallback._write_cache(self.path, self.identity, NOW, True, 60))
        self.assertTrue(fallback._cache_is_valid(self.path, self.identity, NOW, 300))
        self.assertIsNone(
            fallback._cache_is_valid(
                self.path, self.identity, NOW + dt.timedelta(seconds=60), 300
            )
        )
        self.assertIsNone(
            fallback._cache_is_valid(
                self.path, self.identity, NOW - dt.timedelta(seconds=1), 300
            )
        )

    def test_config_ttl_zero_disables_cache(self):
        self.assertTrue(fallback._write_cache(self.path, self.identity, NOW, True, 300))
        self.assertIsNone(fallback._cache_is_valid(self.path, self.identity, NOW, 0))

    def test_oversized_and_malformed_files(self):
        self.path.write_text("x" * (fallback.CACHE_MAX_BYTES + 1), encoding="utf-8")
        self.assertIsNone(fallback._cache_is_valid(self.path, self.identity, NOW, 300))
        self.path.write_text("{", encoding="utf-8")
        self.assertIsNone(fallback._cache_is_valid(self.path, self.identity, NOW, 300))

    def test_identity_changes(self):
        base = self.identity["config"]
        variants = [
            dict(org="other-org"),
            dict(month="2026-11"),
            dict(allowance="12"),
            dict(threshold="95"),
            dict(ttl=60),
            dict(github_runner="ubuntu-24.04"),
            dict(fallback_runner="other"),
            dict(classes={"actions_linux": "excluded"}),
            dict(override="github"),
            dict(api_root_value="https://ghe.example.com/api/v3"),
        ]
        for variant in variants:
            with self.subTest(variant=variant):
                arguments = {
                    "org": "example-org",
                    "month": "2026-12",
                    "allowance": "18",
                    "threshold": "99",
                    "ttl": 300,
                    "github_runner": "ubuntu-latest",
                    "fallback_runner": "vendor",
                    "classes": self.classes,
                    "override": "auto",
                    "api_root_value": "https://api.github.com",
                }
                arguments.update(variant)
                digest = fallback.config_digest(**arguments)
                self.assertNotEqual(base, digest)

    def test_key_format_and_sanitisation(self):
        prefix = fallback.cache_prefix(self.identity)
        key = fallback.cache_key(self.identity, "bad/run", "bad attempt")
        self.assertTrue(prefix.startswith("runner-fallback-v"))
        self.assertTrue(key.startswith(prefix))
        self.assertLessEqual(len(key), 512)
        self.assertNotIn("\n", key)
        self.assertIn("-0-1-", key)


class DecideTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "decision.json"

    def make_api(self, value, public=None, error=None, public_error=None):
        class Api:
            def __init__(self):
                self.calls = []
                self.tokens = []

            def __call__(self, token, path, budget=None, allow_pagination=False):
                self.calls.append(path)
                self.tokens.append(token)
                if "/billing/usage" in path:
                    if error is not None:
                        raise error
                    return copy.deepcopy(value)
                if "/repos" in path:
                    if public_error is not None:
                        raise public_error
                    return copy.deepcopy(public or [])
                raise AssertionError(path)

        return Api()

    def decide(self, api, **kwargs):
        arguments = {
            "org": "example-org",
            "token": "token",
            "allowance": "18",
            "threshold": "99",
            "github": "ubuntu-latest",
            "fallback": "vendor-linux",
            "ttl": 300,
            "path": self.path,
            "now": NOW,
            "api": api,
            "api_root_value": "https://api.github.com",
        }
        arguments.update(kwargs)
        return fallback.decide(**arguments)

    def test_below_threshold_uses_github_and_caches(self):
        api = self.make_api(report(row(gross="6")))
        decision = self.decide(api)
        self.assertEqual(decision.runner, "ubuntu-latest")
        self.assertEqual(decision.source, "live")
        self.assertTrue(decision.cacheable)
        self.assertEqual(len(api.calls), 2)
        self.assertTrue(self.path.exists())
        cached = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertFalse(cached["fallback"])
        self.assertEqual(cached["ttl"], 300)

    def test_cache_hit_skips_api(self):
        first = self.make_api(report(row(gross="6")))
        self.assertEqual(self.decide(first).source, "live")
        second = self.make_api(report(row(gross="6")))
        decision = self.decide(second)
        self.assertEqual(decision.source, "cache")
        self.assertEqual(decision.runner, "ubuntu-latest")
        self.assertEqual(second.calls, [])

    def test_expired_cache_refreshes(self):
        first = self.make_api(report(row(gross="6")))
        self.decide(first, now=NOW)
        second = self.make_api(report(row(gross="6")))
        decision = self.decide(second, now=NOW + dt.timedelta(seconds=300))
        self.assertEqual(decision.source, "live")
        self.assertEqual(len(second.calls), 2)

    def test_zero_ttl_disables_cache(self):
        first = self.make_api(report(row(gross="6")))
        self.decide(first, ttl=0)
        self.assertFalse(self.path.exists())
        second = self.make_api(report(row(gross="6")))
        self.assertEqual(self.decide(second, ttl=0).source, "live")

    def test_missing_token_selects_fallback(self):
        api = self.make_api(report(row(gross="0")))
        decision = self.decide(api, token="")
        self.assertEqual(decision.runner, "vendor-linux")
        self.assertEqual(decision.source, "billing-unavailable")
        self.assertEqual(decision.reason, "missing-credentials")
        self.assertEqual(api.calls, [])

    def test_overrides_skip_billing_and_cache(self):
        for value, expected in (
            ("github", "ubuntu-latest"),
            ("fallback", "vendor-linux"),
        ):
            with self.subTest(value=value):
                api = self.make_api(report(row(gross="0")))
                decision = self.decide(api, override=value)
                self.assertEqual(decision.runner, expected)
                self.assertEqual(decision.source, "override")
                self.assertEqual(decision.reason, "manual-override")
                self.assertFalse(decision.cacheable)
                self.assertEqual(api.calls, [])
                self.assertFalse(self.path.exists())

    def test_billing_errors_select_fallback(self):
        for api, reason in (
            (self.make_api(None, error=fallback.BillingError("http-401")), "http-401"),
            (self.make_api("not a report"), "malformed-response"),
            (self.make_api(report(row(sku="actions_future"))), "unknown-sku"),
            (self.make_api(report(row(date="2026-11-30"))), "unexpected-billing-date"),
        ):
            with self.subTest(reason=reason):
                decision = self.decide(api)
                self.assertEqual(decision.runner, "vendor-linux")
                self.assertEqual(decision.source, "billing-unavailable")
                self.assertEqual(decision.reason, reason)
                self.assertFalse(self.path.exists())

    def test_public_repository_is_excluded(self):
        api = self.make_api(
            report(
                row(gross="9", repo="example-org/private"),
                row(gross="60", repo="example-org/public"),
            ),
            public=[
                {
                    "name": "public",
                    "full_name": "example-org/public",
                    "private": False,
                }
            ],
        )
        decision = self.decide(api)
        self.assertEqual(decision.runner, "ubuntu-latest")
        self.assertEqual(decision.source, "live")

    def test_visibility_failure_selects_fallback(self):
        api = self.make_api(
            report(row(gross="6")),
            public_error=fallback.BillingError("http-403"),
        )
        decision = self.decide(api)
        self.assertEqual(decision.source, "billing-unavailable")
        self.assertEqual(decision.reason, "http-403")

    def test_visibility_not_needed_for_larger_runner(self):
        api = self.make_api(
            report(
                row(
                    sku="actions_linux_4_core",
                    gross="24",
                    repo="example-org/public",
                )
            )
        )
        decision = self.decide(api)
        self.assertEqual(decision.runner, "vendor-linux")
        self.assertEqual(len(api.calls), 1)

    def test_visibility_not_needed_without_repository(self):
        api = self.make_api(report(row(gross="6", repo=None)))
        decision = self.decide(api)
        self.assertEqual(decision.runner, "ubuntu-latest")
        self.assertEqual(len(api.calls), 1)

    def test_sandbox_usage_is_counted(self):
        api = self.make_api(
            report(
                row(
                    product="Sandbox",
                    sku="sandbox_linux",
                    gross="20",
                    repo=None,
                )
            )
        )
        decision = self.decide(api)
        self.assertEqual(decision.runner, "vendor-linux")
        self.assertEqual(len(api.calls), 1)

    def test_near_threshold_does_not_write_zero_ttl(self):
        api = self.make_api(report(row(gross="17.70")))
        decision = self.decide(api)
        self.assertEqual(decision.source, "live")
        self.assertEqual(decision.runner, "ubuntu-latest")
        self.assertFalse(decision.cacheable)
        self.assertFalse(self.path.exists())

    def test_near_threshold_removes_restored_cache(self):
        self.path.write_text("stale", encoding="utf-8")
        api = self.make_api(report(row(gross="17.70")))
        self.decide(api)
        self.assertFalse(self.path.exists())

    def test_short_cache_band(self):
        api = self.make_api(report(row(gross="16.50")))
        self.decide(api)
        cached = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(cached["ttl"], 60)
        second = self.make_api(report(row(gross="16.50")))
        decision = self.decide(second, now=NOW + dt.timedelta(seconds=59))
        self.assertEqual(decision.source, "cache")

    def test_fallback_decision_is_cached(self):
        api = self.make_api(report(row(gross="18")))
        decision = self.decide(api)
        self.assertEqual(decision.runner, "vendor-linux")
        self.assertTrue(decision.cacheable)
        second = self.make_api(report(row(gross="18")))
        cached = self.decide(second, now=NOW + dt.timedelta(seconds=299))
        self.assertEqual(cached.source, "cache")
        self.assertEqual(cached.runner, "vendor-linux")

    def test_cache_isolated_by_api_root_and_configuration(self):
        first = self.make_api(report(row(gross="6")))
        self.decide(first)
        second = self.make_api(report(row(gross="6")))
        with mock.patch.dict(
            os.environ, {"GITHUB_API_URL": "https://ghe.example.com/api/v3"}
        ):
            decision = self.decide(
                second, api_root_value="https://ghe.example.com/api/v3"
            )
        self.assertEqual(decision.source, "live")
        third = self.make_api(report(row(gross="6")))
        decision = self.decide(third, fallback="other-fallback")
        self.assertEqual(decision.source, "live")

    def test_cache_write_failure_is_best_effort(self):
        blocker = Path(self.temp.name) / "blocker"
        blocker.write_text("x", encoding="utf-8")
        api = self.make_api(report(row(gross="6")))
        decision = self.decide(api, path=blocker / "decision.json")
        self.assertEqual(decision.source, "live")
        self.assertFalse(decision.cacheable)

    def test_visibility_token_is_used(self):
        api = self.make_api(
            report(row(gross="6")),
            public=[],
        )
        self.decide(api, visibility_token="visibility-token")
        self.assertEqual(api.tokens[0], "token")
        self.assertEqual(api.tokens[1], "visibility-token")

    def test_invalid_configuration(self):
        api = self.make_api(report(row(gross="6")))
        cases = [
            {"org": "bad org"},
            {"now": dt.datetime(2026, 12, 10)},
            {"github": "same", "fallback": "same"},
            {"ttl": -1},
            {"ttl": 3601},
            {"override": "other"},
            {"allowance": "0"},
            {"threshold": "0"},
            {"threshold": "101"},
            {"budget_seconds": 0},
            {"budget_seconds": 301},
            {"token": "bad\ntoken"},
            {"visibility_token": "bad\ntoken"},
            {"api_root_value": "http://evil.example.com"},
            {"sku_classes_override": {"x": "bad"}},
        ]
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(fallback.ConfigurationError):
                    self.decide(api, **kwargs)


class ConfigAndMainTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.temp_path = Path(self.temp.name)
        self.output = self.temp_path / "output"
        self.cache = self.temp_path / "cache.json"
        self.env = {
            "TARGET_ORG": "example-org",
            "BILLING_TOKEN": "token",
            "ALLOWANCE": "18",
            "THRESHOLD": "99",
            "GITHUB_RUNNER": "ubuntu-latest",
            "FALLBACK_RUNNER": "vendor-linux",
            "CACHE_TTL": "300",
            "CACHE_FILE": str(self.cache),
            "GITHUB_OUTPUT": str(self.output),
            "API_URL": "https://api.github.com",
            "REQUEST_BUDGET": "60",
            "GITHUB_RUN_ID": "123",
            "GITHUB_RUN_ATTEMPT": "2",
        }

    def read_output(self):
        result = {}
        for line in self.output.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            result[key] = value
        return result

    def test_read_config(self):
        config = fallback._read_config(self.env, "select")
        self.assertEqual(config["org"], "example-org")
        self.assertEqual(config["ttl"], 300)
        self.assertEqual(config["request_budget"], 60)
        self.assertEqual(config["override"], "auto")
        self.assertEqual(config["api_root"], "https://api.github.com")
        self.assertIn("actions_linux", config["classes"])

    def test_read_config_requires_fields(self):
        for field in (
            "TARGET_ORG",
            "ALLOWANCE",
            "GITHUB_RUNNER",
            "FALLBACK_RUNNER",
            "CACHE_FILE",
            "GITHUB_OUTPUT",
        ):
            with self.subTest(field=field):
                env = dict(self.env)
                del env[field]
                with self.assertRaises(fallback.ConfigurationError):
                    fallback._read_config(env, "select")

    def test_read_config_invalid_values(self):
        cases = [
            {"TARGET_ORG": "bad org"},
            {"ALLOWANCE": "0"},
            {"THRESHOLD": "0"},
            {"THRESHOLD": "101"},
            {"CACHE_TTL": "-1"},
            {"CACHE_TTL": "3601"},
            {"CACHE_TTL": "x"},
            {"REQUEST_BUDGET": "9"},
            {"REQUEST_BUDGET": "301"},
            {"OVERRIDE": "other"},
            {"SKU_CLASSES": "not json"},
            {"SKU_CLASSES": "[]"},
            {"SKU_CLASSES": '{"x": "bad"}'},
            {"BILLING_TOKEN": "bad\ntoken"},
            {"VISIBILITY_TOKEN": "bad\ntoken"},
            {"API_URL": "http://evil.example.com"},
            {"GITHUB_RUNNER": "same", "FALLBACK_RUNNER": "same"},
        ]
        for update in cases:
            with self.subTest(update=update):
                env = dict(self.env)
                env.update(update)
                with self.assertRaises(fallback.ConfigurationError):
                    fallback._read_config(env, "select")

    def test_write_output(self):
        fallback._write_output(self.output, {"a": "1"})
        fallback._write_output(self.output, {"b": "2"})
        self.assertEqual(self.read_output(), {"a": "1", "b": "2"})
        with self.assertRaises(fallback.ConfigurationError):
            fallback._write_output(self.output, {"bad key": "1"})
        with self.assertRaises(fallback.ConfigurationError):
            fallback._write_output(self.output, {"x": "line\nbreak"})

    def test_version_and_unknown_argument(self):
        with mock.patch("builtins.print") as printer:
            self.assertEqual(fallback.main(["--version"]), 0)
            printer.assert_called_with(fallback.VERSION)
        with mock.patch("builtins.print") as printer:
            self.assertEqual(fallback.main(["bogus"]), 1)
            self.assertTrue(printer.call_args[0][0].startswith("::error::"))

    def test_cache_key_mode(self):
        env = dict(self.env)
        del env["CACHE_FILE"]
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(fallback.main(["--cache-key"]), 0)
        output = self.read_output()
        self.assertIn("prefix", output)
        self.assertIn("key", output)
        self.assertTrue(output["key"].startswith(output["prefix"]))
        self.assertIn("-123-2-", output["key"])

    def test_select_mode_writes_outputs_and_warning(self):
        decision = fallback.Decision(
            "vendor-linux", "billing-unavailable", False, "http-401"
        )
        with mock.patch.dict(os.environ, self.env, clear=True):
            with mock.patch.object(fallback, "decide", return_value=decision):
                with mock.patch("builtins.print") as printer:
                    self.assertEqual(fallback.main([]), 0)
        self.assertEqual(
            self.read_output(),
            {
                "runner": "vendor-linux",
                "source": "billing-unavailable",
                "reason": "http-401",
                "cacheable": "false",
            },
        )
        self.assertIn("::warning::", printer.call_args[0][0])

    def test_select_mode_override_notice(self):
        decision = fallback.Decision(
            "vendor-linux", "override", False, "manual-override"
        )
        with mock.patch.dict(os.environ, self.env, clear=True):
            with mock.patch.object(fallback, "decide", return_value=decision):
                with mock.patch("builtins.print") as printer:
                    self.assertEqual(fallback.main([]), 0)
        self.assertIn("::notice::", printer.call_args[0][0])

    def test_select_mode_errors(self):
        with mock.patch.dict(os.environ, self.env, clear=True):
            with mock.patch.object(
                fallback,
                "decide",
                side_effect=fallback.ConfigurationError("boom"),
            ):
                with mock.patch("builtins.print") as printer:
                    self.assertEqual(fallback.main([]), 1)
        self.assertIn("Invalid selector configuration", printer.call_args[0][0])
        with mock.patch.dict(os.environ, self.env, clear=True):
            with mock.patch.object(fallback, "decide", side_effect=ValueError("boom")):
                with mock.patch("builtins.print") as printer:
                    self.assertEqual(fallback.main([]), 1)
        self.assertIn("Selector failure", printer.call_args[0][0])

    def test_missing_output_file_is_an_error(self):
        env = dict(self.env)
        env["GITHUB_OUTPUT"] = str(self.temp_path / "missing" / "output")
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(
                fallback,
                "decide",
                return_value=fallback.Decision("ubuntu-latest", "live"),
            ):
                self.assertEqual(fallback.main([]), 1)

    def test_warning_messages(self):
        self.assertIn(
            "Billing token not provided",
            fallback._warning_for("missing-credentials"),
        )
        self.assertIn("rejected", fallback._warning_for("http-401"))
        self.assertIn("unreachable", fallback._warning_for("network-error"))
        self.assertIn("timed out", fallback._warning_for("request-timeout"))
        self.assertIn("Unknown Actions SKU", fallback._warning_for("unknown-sku"))
        self.assertIn(
            "repository visibility",
            fallback._warning_for("repository-visibility-unavailable"),
        )
        self.assertIn("http-500", fallback._warning_for("http-500"))

    def test_int_env(self):
        self.assertEqual(fallback._int_env({"X": "3"}, "X", 0), 3)
        self.assertEqual(fallback._int_env({}, "X", 3), 3)
        for value in ("x", "1.5", True):
            with self.subTest(value=value):
                with self.assertRaises(fallback.ConfigurationError):
                    fallback._int_env({"X": value}, "X", 0)
        with self.assertRaises(fallback.ConfigurationError):
            fallback._int_env({"X": "0"}, "X", minimum=1)
        with self.assertRaises(fallback.ConfigurationError):
            fallback._int_env({"X": "2"}, "X", maximum=1)
        with self.assertRaises(fallback.ConfigurationError):
            fallback._int_env({}, "X")


class FixtureTests(unittest.TestCase):
    def test_below_fixture(self):
        value = fallback.used_compute(
            load_fixture("usage_below.json"),
            TODAY,
            expected_organization="example-below",
        )
        self.assertEqual(value, Decimal("11"))

    def test_above_fixture(self):
        value = fallback.used_compute(
            load_fixture("usage_above.json"),
            TODAY,
            expected_organization="example-above",
        )
        self.assertEqual(value, Decimal("18"))

    def test_public_fixture(self):
        value = fallback.used_compute(
            load_fixture("usage_public.json"),
            TODAY,
            expected_organization="example-public",
        )
        self.assertEqual(value, Decimal("69"))
        filtered = fallback.used_compute(
            load_fixture("usage_public.json"),
            TODAY,
            expected_organization="example-public",
            public_repositories={"example-public/public-repo"},
        )
        self.assertEqual(filtered, Decimal("9"))

    def test_larger_public_fixture(self):
        value = fallback.used_compute(
            load_fixture("usage_larger_public.json"),
            TODAY,
            expected_organization="example-larger",
            public_repositories={"example-larger/public-repo"},
        )
        self.assertEqual(value, Decimal("24"))

    def test_sandbox_and_empty_fixtures(self):
        self.assertEqual(
            fallback.used_compute(
                load_fixture("usage_sandbox.json"),
                TODAY,
                expected_organization="example-sandbox",
            ),
            Decimal("20"),
        )
        self.assertEqual(
            fallback.used_compute(
                load_fixture("usage_empty.json"),
                TODAY,
                expected_organization="example-empty",
            ),
            0,
        )

    def test_malformed_and_unknown_fixtures(self):
        with self.assertRaises(fallback.BillingError):
            fallback.used_compute(
                load_fixture("usage_malformed.json"),
                TODAY,
                expected_organization="example-malformed",
            )
        with self.assertRaises(fallback.UnknownSKUError):
            fallback.used_compute(
                load_fixture("usage_unknown_sku.json"),
                TODAY,
                expected_organization="example-unknown",
            )
        with self.assertRaises(fallback.BillingError):
            fallback.used_compute(
                load_fixture("usage_prior_month.json"),
                TODAY,
                expected_organization="example-prior",
            )


if __name__ == "__main__":
    unittest.main()
