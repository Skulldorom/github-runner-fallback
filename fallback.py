"""Select a runner on demand using GitHub compute usage."""
import datetime as dt
import json
import os
import re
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



DEFAULT_SKUS = {"actions_linux": "included", "actions_linux_arm": "included",
                "actions_linux_slim": "included", "actions_windows": "included",
                "actions_macos": "included"}


def adaptive_ttl(used, allowance, threshold, ttl):
    """Cap cache lifetime near the configured switching threshold."""
    used, allowance, threshold = map(amount, (used, allowance, threshold))
    percent = used * 100 / allowance
    if percent >= threshold:
        return ttl
    if percent >= min(Decimal(98), threshold - 1):
        return 0
    if percent >= min(Decimal(90), threshold - 5):
        return min(ttl, 60)
    return ttl


def decide(org, token, allowance, threshold, github, fallback, ttl, path,
           now=None, api=request, sku_classes=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    today = now.date()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", org):
        raise ValueError("Invalid organization")
    label(github)
    label(fallback)
    if github == fallback or not 0 <= ttl <= 3600:
        raise ValueError("Invalid labels or TTL")
    select(0, allowance, threshold)
    classes = DEFAULT_SKUS if sku_classes is None else sku_classes
    if not isinstance(classes, dict) or not classes or not all(
            v in ("included", "paid", "excluded") for v in classes.values()):
        raise ValueError("Invalid SKU mapping")
    identity = {"org": org.lower(), "month": today.strftime("%Y-%m"),
                "sku_classes": classes}
    # Cache only a threshold decision, never credentials or billing totals.
    identity.update(allowance=str(amount(allowance)), threshold=str(amount(threshold)))
    if token and ttl:
        try:
            if path.stat().st_size > 8192:
                raise ValueError("Oversized cache")
            cached = json.loads(path.read_text())
            age = now.timestamp() - cached["observed"]
            if (cached["identity"] == identity and 0 <= age < ttl
                    and type(cached["fallback"]) is bool
                    and type(cached["ttl"]) is int
                    and 0 <= cached["ttl"] <= ttl and age < cached["ttl"]):
                return fallback if cached["fallback"] else github, "cache"
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError):
            pass
    try:
        if not token:
            raise ValueError("Missing billing token")
        report = api(token, f"/organizations/{org}/settings/billing/usage?year={today.year}&month={today.month}")
        used = used_compute(report, today, classes)
        use_fallback = select(used, allowance, threshold)
        effective_ttl = adaptive_ttl(used, allowance, threshold, ttl)
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError):
        return fallback, "billing-unavailable"
    if ttl:
        try:
            path.unlink(missing_ok=True)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"identity": identity, "observed": now.timestamp(),
                                        "fallback": use_fallback, "ttl": effective_ttl}))
        except OSError:
            pass
    return fallback if use_fallback else github, "live"


def main():
    env = os.environ
    try:
        classes = json.loads(env["SKU_CLASSES"]) if env.get("SKU_CLASSES") else None
        runner, source = decide(
            env["TARGET_ORG"], env.get("BILLING_TOKEN", ""),
            env["ALLOWANCE"], env.get("THRESHOLD", "99"),
            env["GITHUB_RUNNER"], env["FALLBACK_RUNNER"],
            int(env.get("CACHE_TTL", "300")), Path(env["CACHE_FILE"]),
            sku_classes=classes)
        with open(env["GITHUB_OUTPUT"], "a") as out:
            out.write(f"runner={runner}\nsource={source}\n")
        print("Runner selection completed: " + source)
        return 0
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError):
        print("Invalid selector configuration or output failure")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
