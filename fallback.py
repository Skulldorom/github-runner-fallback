"""Switch existing organization runner variables using GitHub compute usage."""
import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.request
from decimal import Decimal
from pathlib import Path


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("Unexpected redirect")


def request(token, path, method="GET", payload=None):
    req = urllib.request.Request(
        "https://api.github.com" + path, method=method,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Authorization": "Bearer " + token,
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28",
                 "Content-Type": "application/json",
                 "User-Agent": "github-runner-fallback"})
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as response:
        raw = response.read(16 * 1024 * 1024 + 1)
        if len(raw) > 16 * 1024 * 1024:
            raise ValueError("Response too large")
        if response.headers.get("Link"):
            raise ValueError("Unexpected pagination; refusing incomplete data")
        return json.loads(raw, parse_float=Decimal) if raw else None


def amount(value):
    if isinstance(value, bool):
        raise ValueError("Invalid amount")
    n = Decimal(str(value))
    if not n.is_finite() or n < 0 or n > 10**12:
        raise ValueError("Invalid amount")
    return n


def used_compute(report, today, sku_classes):
    """Included eligible Actions compute at list price, not net charges."""
    rows = report["usageItems"]
    if not isinstance(rows, list):
        raise ValueError("Invalid billing rows")
    total = Decimal(0)
    for row in rows:
        if row["product"].lower() != "actions":
            continue
        if row["unitType"].lower() not in ("minute", "minutes"):
            continue
        date = dt.date.fromisoformat(row["date"])
        if date.year != today.year or date.month != today.month or date > today:
            raise ValueError("Unexpected billing date")
        classification = sku_classes[row["sku"]]
        if classification not in ("included", "paid", "excluded"):
            raise ValueError("Unknown SKU class")
        if classification == "included":
            total += amount(row["grossAmount"])
    return total


def select(used, allowance, percent):
    used, allowance, percent = map(amount, (used, allowance, percent))
    if not allowance or not 0 < percent <= 100:
        raise ValueError("Invalid allowance or threshold")
    return used * 100 >= allowance * percent


def label(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value):
        raise ValueError("Expected a single runner label")
    return value


def validate(config):
    orgs = config["organizations"]
    if not isinstance(orgs, list) or not orgs:
        raise ValueError("Organizations required")
    seen = set()
    for org in orgs:
        name = org["name"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", name) or name.lower() in seen:
            raise ValueError("Invalid or duplicate organization")
        seen.add(name.lower())
        select(0, org["included_compute_usd"], org.get("switch_at_percent", 90))
        classes = org["sku_classes"]
        if not isinstance(classes, dict) or not classes or not all(
                v in ("included", "paid", "excluded") for v in classes.values()):
            raise ValueError("Invalid SKU mapping")
        routes = org["variables"]
        if not isinstance(routes, dict) or not routes:
            raise ValueError("Variables required")
        for name, route in routes.items():
            if not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,99}", name) or name.startswith("GITHUB_"):
                raise ValueError("Invalid variable name")
            if label(route["github"]) == label(route["fallback"]):
                raise ValueError("Runner labels must differ")
    return orgs


def switch(org, billing_token, write_token, apply=False, today=None, api=request):
    today = today or dt.datetime.now(dt.timezone.utc).date()
    name = org["name"]
    report = api(billing_token, f"/organizations/{name}/settings/billing/usage?year={today.year}&month={today.month}")
    used = used_compute(report, today, org["sku_classes"])
    fallback = select(used, org["included_compute_usd"], org.get("switch_at_percent", 90))
    plans = []
    for var, route in org["variables"].items():
        path = f"/orgs/{name}/actions/variables/{var}"
        current = api(write_token, path)
        if current["visibility"] != "selected" or current["value"] not in (route["github"], route["fallback"]):
            raise ValueError("Refusing unmanaged or broadly scoped variable")
        desired = route["fallback" if fallback else "github"]
        plans.append((var, path, current["value"], desired))
    for var, path, current, desired in plans:
        if apply and current != desired:
            check = api(write_token, path)
            if check["visibility"] != "selected" or check["value"] != current:
                raise ValueError("Variable changed during check")
            api(write_token, path, "PATCH", {"value": desired})
            check = api(write_token, path)
            if check["value"] != desired or check["visibility"] != "selected":
                raise ValueError("Publication verification failed")
        # Never print organization, usage, labels or tokens in public logs.
        print(json.dumps({"mode": "apply" if apply else "dry-run",
                          "decision": "fallback" if fallback else "github",
                          "changed": apply and current != desired,
                          "change_needed": current != desired}))
    return fallback


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", default="config.json")
    p.add_argument("--apply", action="store_true")
    args = p.parse_args()
    try:
        config = validate(json.loads(Path(args.config).read_text()))
        billing = os.environ["BILLING_TOKEN"]
        writer = os.environ["VARIABLES_TOKEN"]
        if not billing or not writer or billing == writer:
            raise ValueError("Separate credentials required")
    except (OSError, KeyError, ValueError, TypeError, ArithmeticError):
        print("Configuration or credential error", file=sys.stderr)
        return 1
    failed = False
    for org in config:
        try:
            switch(org, billing, writer, args.apply)
        except (OSError, KeyError, ValueError, TypeError, ArithmeticError):
            print("Billing or variable operation failed; inspect configuration privately", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
