import datetime as dt
import tempfile
import unittest
from pathlib import Path
from fallback import adaptive_ttl, decide, select, used_compute

NOW = dt.datetime(2026, 12, 10, tzinfo=dt.timezone.utc)


def report(cost, date="2026-12-10", sku="actions_linux"):
    return {"usageItems": [{"product": "Actions", "unitType": "minutes",
                            "sku": sku, "date": date, "grossAmount": cost}]}


class Tests(unittest.TestCase):
    def test_threshold(self):
        self.assertFalse(select("17.81", 18, 99))
        self.assertTrue(select("17.82", 18, 99))

    def test_paid_sku(self):
        self.assertEqual(used_compute(report(99, sku="large"), NOW.date(), {"large": "paid"}), 0)

    def test_wrong_month(self):
        with self.assertRaises(ValueError):
            used_compute(report(1, "2026-11-30"), NOW.date(), {"actions_linux": "included"})

    def test_invalid_amount(self):
        with self.assertRaises(ValueError):
            select("NaN", 18, 95)

    def test_cache_and_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decision.json"
            calls = []
            def run(cost, now=NOW, token="fixture", ttl=300, threshold=95):
                def api(*args):
                    calls.append(1)
                    return report(cost, now.date().isoformat())
                return decide("example-org", token, 18, threshold, "ubuntu-latest",
                              "vendor-linux", ttl, path, now, api)
            self.assertEqual(run(17.1), ("vendor-linux", "live"))
            self.assertEqual(run(0), ("vendor-linux", "cache"))
            self.assertEqual(len(calls), 1)
            self.assertEqual(run(0, NOW + dt.timedelta(seconds=300)), ("ubuntu-latest", "live"))
            self.assertEqual(run(17.1, NOW + dt.timedelta(seconds=301), threshold=90), ("vendor-linux", "live"))
            self.assertEqual(run(0, NOW.replace(month=1, year=2027, day=1)), ("ubuntu-latest", "live"))
            self.assertEqual(run(0, token=""), ("vendor-linux", "billing-unavailable"))
            self.assertEqual(run(0, ttl=0), ("ubuntu-latest", "live"))

    def test_unknown_sku_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "decision.json"
            self.assertEqual(decide("example-org", "fixture", 18, 95, "ubuntu-latest",
                "vendor-linux", 300, p, NOW, lambda *_: report(1, sku="unknown")),
                ("vendor-linux", "billing-unavailable"))
            self.assertFalse(p.exists())

    def test_adaptive_boundaries(self):
        for used, expected in [("16.19", 300), ("16.20", 60),
                               ("17.63", 60), ("17.64", 0),
                               ("17.81", 0), ("17.82", 300)]:
            with self.subTest(used=used):
                self.assertEqual(adaptive_ttl(used, 18, 99, 300), expected)
        self.assertEqual(adaptive_ttl("16.20", 18, 99, 20), 20)
        self.assertEqual(adaptive_ttl("17.00", 18, 95, 300), 0)
        self.assertEqual(adaptive_ttl("17.82", 18, 99, 0), 0)

    def test_adaptive_cache_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decision.json"
            def run(cost, seconds):
                return decide("example-org", "fixture", 18, 99, "ubuntu-latest",
                              "vendor-linux", 300, path,
                              NOW + dt.timedelta(seconds=seconds), lambda *_: report(cost))
            self.assertEqual(run("16.20", 0), ("ubuntu-latest", "live"))
            self.assertEqual(run("17.64", 59), ("ubuntu-latest", "cache"))
            self.assertEqual(run("17.64", 60), ("ubuntu-latest", "live"))
            self.assertEqual(run("17.82", 61), ("vendor-linux", "live"))
            self.assertEqual(run("17.82", 62), ("vendor-linux", "cache"))
