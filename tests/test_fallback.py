import datetime as dt
import unittest
from fallback import select, used_compute, switch, validate

TODAY = dt.date(2026, 12, 10)
ORG = {"name": "example-org", "included_compute_usd": "18",
       "sku_classes": {"actions_linux": "included", "large": "paid"},
       "variables": {"CI_RUNNER": {"github": "ubuntu-latest", "fallback": "vendor-linux"}}}


def report(cost, sku="actions_linux", date="2026-12-10"):
    return {"usageItems": [{"product": "Actions", "unitType": "minutes",
                            "sku": sku, "date": date, "grossAmount": cost, "netAmount": 0}]}


class Tests(unittest.TestCase):
    def test_threshold(self):
        self.assertFalse(select("16.19", 18, 90))
        self.assertTrue(select("16.20", 18, 90))

    def test_paid_sku(self):
        self.assertEqual(used_compute(report(99, "large"), TODAY, ORG["sku_classes"]), 0)

    def test_unknown_sku(self):
        with self.assertRaises(KeyError):
            used_compute(report(1, "unknown"), TODAY, ORG["sku_classes"])

    def test_wrong_month(self):
        with self.assertRaises(ValueError):
            used_compute(report(1, date="2026-11-30"), TODAY, ORG["sku_classes"])

    def test_invalid_amount(self):
        with self.assertRaises(ValueError):
            select("NaN", 18, 90)

    def test_validation(self):
        self.assertEqual(validate({"organizations": [ORG]}), [ORG])
        with self.assertRaises(ValueError):
            validate({"organizations": [ORG, ORG]})

    def exercise(self, cost, initial, apply, visibility="selected"):
        writes = []
        state = {"value": initial, "visibility": visibility}
        def api(token, path, method="GET", payload=None):
            if "/billing/" in path:
                return report(cost)
            if method == "PATCH":
                writes.append(payload)
                state.update(payload)
            return dict(state)
        result = switch(ORG, "billing", "writer", apply, TODAY, api)
        return result, writes

    def test_dry_run(self):
        self.assertEqual(self.exercise(17, "ubuntu-latest", False), (True, []))

    def test_switch(self):
        self.assertEqual(self.exercise(17, "ubuntu-latest", True),
                         (True, [{"value": "vendor-linux"}]))

    def test_idempotent(self):
        self.assertEqual(self.exercise(17, "vendor-linux", True), (True, []))

    def test_renewal(self):
        self.assertEqual(self.exercise(0, "vendor-linux", True),
                         (False, [{"value": "ubuntu-latest"}]))

    def test_refuse_external_value(self):
        with self.assertRaises(ValueError):
            self.exercise(17, "manual-runner", True)

    def test_refuse_broad_scope(self):
        with self.assertRaises(ValueError):
            self.exercise(17, "ubuntu-latest", True, "all")
