import datetime as dt
import tempfile
import unittest
from pathlib import Path
from fallback import decide, select, used_compute

NOW = dt.datetime(2026, 12, 10, tzinfo=dt.timezone.utc)


def report(cost, date="2026-12-10", sku="actions_linux"):
    return {"usageItems": [{"product": "Actions", "unitType": "minutes",
                            "sku": sku, "date": date, "grossAmount": cost}]}


class Tests(unittest.TestCase):
    def test_threshold(self):
        self.assertFalse(select("17.09", 18, 95))
        self.assertTrue(select("17.10", 18, 95))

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
