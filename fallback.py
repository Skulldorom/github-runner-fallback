"""Choose a GitHub-hosted or fallback runner from GitHub Actions billing usage.

The implementation is deliberately dependency-free. It reads the enhanced
billing usage report, sums the list-price cost of eligible private compute in
the current UTC billing month, and compares it with the configured included
compute amount.

Only a small boolean decision is cached. Credentials, raw billing reports and
organization names never enter the cache.
"""

import contextlib
import datetime as dt
import functools
import hashlib
import json
import math
import os
import re
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from pathlib import Path

VERSION = "1.0.0"
DEFAULT_API_ROOT = "https://api.github.com"
# The enhanced billing endpoints are documented with this version and the
# current "Automate usage reporting" tutorial still uses it.
API_VERSION = "2022-11-28"
USER_AGENT = "github-runner-fallback/" + VERSION
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
REQUEST_TIMEOUT_SECONDS = 15.0
REQUEST_BUDGET_SECONDS = 60.0
MIN_REQUEST_BUDGET_SECONDS = 10
MAX_REQUEST_BUDGET_SECONDS = 300
MAX_ATTEMPTS = 3
CACHE_VERSION = 4
CACHE_MAX_BYTES = 8192
MAX_PUBLIC_REPO_PAGES = 50
PUBLIC_REPO_PAGE_SIZE = 100
MAX_SKU_MAPPING_ENTRIES = 1000
MAX_AMOUNT = Decimal(10**12)

CLASS_INCLUDED = "included"
CLASS_PUBLIC_FREE = "public-free"
CLASS_EXCLUDED = "excluded"
SKU_CLASS_VALUES = (CLASS_INCLUDED, CLASS_PUBLIC_FREE, CLASS_EXCLUDED)
SKU_CLASS_ALIASES = {"paid": CLASS_EXCLUDED}

# Standard GitHub-hosted runners are free in public repositories. These SKUs
# are therefore counted only for private/internal repositories. The list and
# spelling come from GitHub's product/SKU reference and Actions runner pricing.
_STANDARD_RUNNER_SKUS = (
    "actions_linux",
    "actions_linux_slim",
    "actions_linux_arm",
    "actions_windows",
    "actions_windows_arm",
    "actions_macos",
)

# GitHub-hosted larger, GPU and macOS larger runners draw from included compute
# on Team/Enterprise accounts, which are the only plans where they are
# available. Unlike standard runners, larger runners are billed in public
# repositories, so they are never public-free.
_LARGER_RUNNER_SKUS = (
    "actions_linux_2_core_advanced",
    "actions_linux_4_core",
    "actions_linux_8_core",
    "actions_linux_16_core",
    "actions_linux_32_core",
    "actions_linux_64_core",
    "actions_linux_96_core",
    "actions_linux_2_core_arm",
    "actions_linux_4_core_arm",
    "actions_linux_8_core_arm",
    "actions_linux_16_core_arm",
    "actions_linux_32_core_arm",
    "actions_linux_64_core_arm",
    "actions_linux_4_core_gpu",
    "actions_windows_2_core",
    "actions_windows_2_core_advanced",
    "actions_windows_4_core",
    "actions_windows_8_core",
    "actions_windows_16_core",
    "actions_windows_32_core",
    "actions_windows_64_core",
    "actions_windows_96_core",
    "actions_windows_2_core_arm",
    "actions_windows_4_core_arm",
    "actions_windows_8_core_arm",
    "actions_windows_16_core_arm",
    "actions_windows_32_core_arm",
    "actions_windows_64_core_arm",
    "actions_windows_4_core_gpu",
    "actions_macos_l",
    "actions_macos_xl",
    "actions_macos_5_core",
    "actions_macos_12_core",
    "actions_macos_5_core_m2_pro",
)

# Actions storage has separate allowances and must not consume the included
# compute total. Self-hosted runners are free.
_EXCLUDED_ACTIONS_SKUS = (
    "actions_storage",
    "actions_cache_storage",
    "actions_custom_image_storage",
    "actions_self_hosted",
)

# Cloud sandbox compute and memory share the included compute allowance. The
# snapshot SKU is storage and is excluded.
_INCLUDED_SANDBOX_SKUS = (
    "sandbox_linux",
    "sandbox_memory",
)
_EXCLUDED_SANDBOX_SKUS = ("sandbox_snapshot",)

# Some billing exports drop the "actions_" prefix used by the pricing tables.
# They are accepted as aliases so a valid larger-runner row is not mistaken for
# an unknown SKU.
_PRICING_TABLE_ALIASES = (
    "linux_2_core_advanced",
    "linux_4_core",
    "linux_8_core",
    "linux_16_core",
    "linux_32_core",
    "linux_64_core",
    "linux_96_core",
    "linux_2_core_arm",
    "linux_4_core_arm",
    "linux_8_core_arm",
    "linux_16_core_arm",
    "linux_32_core_arm",
    "linux_64_core_arm",
    "linux_4_core_gpu",
    "windows_2_core",
    "windows_2_core_advanced",
    "windows_4_core",
    "windows_8_core",
    "windows_16_core",
    "windows_32_core",
    "windows_64_core",
    "windows_96_core",
    "windows_2_core_arm",
    "windows_4_core_arm",
    "windows_8_core_arm",
    "windows_16_core_arm",
    "windows_32_core_arm",
    "windows_64_core_arm",
    "windows_4_core_gpu",
    "macos_l",
    "macos_xl",
)


def _build_default_sku_classes():
    classes = {}
    for name in _STANDARD_RUNNER_SKUS:
        classes[name] = CLASS_PUBLIC_FREE
    for name in _LARGER_RUNNER_SKUS:
        classes[name] = CLASS_INCLUDED
        if name.endswith("_arm"):
            classes[name + "64"] = CLASS_INCLUDED
    for name in _PRICING_TABLE_ALIASES:
        classes[name] = CLASS_INCLUDED
    for name in _EXCLUDED_ACTIONS_SKUS:
        classes[name] = CLASS_EXCLUDED
    for name in _INCLUDED_SANDBOX_SKUS:
        classes[name] = CLASS_INCLUDED
    for name in _EXCLUDED_SANDBOX_SKUS:
        classes[name] = CLASS_EXCLUDED
    for name in ("macos_5_core", "macos_12_core"):
        classes[name] = CLASS_INCLUDED
    return classes


DEFAULT_SKU_CLASSES = _build_default_sku_classes()


class ConfigurationError(ValueError):
    """Invalid user configuration. The action must fail, not select silently."""


class BillingError(Exception):
    """Billing information could not be used safely."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class UnknownSKUError(BillingError):
    """The report contains an Actions/Sandbox SKU that is not classified."""


@dataclass(frozen=True)
class Decision:
    runner: str
    source: str
    cacheable: bool = False
    reason: str = ""


class Deadline:
    """A monotonic time budget shared by every request in one decision."""

    def __init__(self, seconds, clock=time.monotonic):
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            raise ValueError("Invalid request budget")
        seconds = float(seconds)
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("Invalid request budget")
        self._clock = clock
        self._deadline = clock() + seconds

    def remaining(self):
        return max(0.0, self._deadline - self._clock())


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise BillingError("unexpected-redirect")


def _reject_json_constant(value):
    raise ValueError("non-finite JSON number: %s" % value)


def _decode_json(raw):
    if not raw:
        raise BillingError("empty-response")
    try:
        return json.loads(
            raw,
            parse_float=Decimal,
            parse_constant=_reject_json_constant,
        )
    except (ValueError, TypeError, ArithmeticError, RecursionError):
        raise BillingError("malformed-response") from None


LOOPBACK_HOSTS = frozenset(("localhost", "127.0.0.1", "::1"))


def _normalize_api_root(value):
    """Validate the structure of an API root and return it normalized."""
    if not isinstance(value, str) or not value or len(value) > 2048:
        raise ConfigurationError("API_URL is invalid")
    if any(ch in value for ch in "\r\n\t "):
        raise ConfigurationError("API_URL is invalid")
    try:
        parsed = urllib.parse.urlsplit(value)
    except ValueError:
        raise ConfigurationError("API_URL is invalid") from None
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme not in ("https", "http"):
        raise ConfigurationError("API_URL must use https")
    if not host:
        raise ConfigurationError("API_URL must include a host")
    if parsed.username or parsed.password:
        raise ConfigurationError("API_URL must not include credentials")
    if parsed.query or parsed.fragment:
        raise ConfigurationError("API_URL must not include a query or fragment")
    if scheme == "http" and host not in LOOPBACK_HOSTS:
        raise ConfigurationError("API_URL must use https outside loopback hosts")
    path = parsed.path or ""
    if path in ("", "/"):
        path = ""
    elif not path.startswith("/") or ".." in path.split("/"):
        raise ConfigurationError("API_URL path is invalid")
    return "%s://%s%s" % (scheme, parsed.netloc, path.rstrip("/"))


def _trusted_api_roots(env):
    """Return API roots that may receive the billing credential.

    The runner-provided GITHUB_API_URL is trusted because the runner itself
    controls it. GitHub.com is always trusted. A user-supplied api-url must
    match one of these roots exactly or be a loopback test server, so a
    different host, port, or path cannot receive the token.
    """
    roots = {DEFAULT_API_ROOT}
    value = env.get("GITHUB_API_URL")
    if isinstance(value, str) and value:
        with contextlib.suppress(ConfigurationError):
            roots.add(_normalize_api_root(value))
    return roots


def validate_api_root(value, env=None):
    """Return a normalized API root or raise ConfigurationError.

    Credentials must never be forwarded to an arbitrary root supplied through
    an action input. Accept GitHub.com, the runner-provided GITHUB_API_URL root,
    or a loopback test server.
    """
    env = os.environ if env is None else env
    root = _normalize_api_root(value)
    host = (urllib.parse.urlsplit(root).hostname or "").lower()
    if host not in LOOPBACK_HOSTS and root not in _trusted_api_roots(env):
        raise ConfigurationError(
            "API_URL is not a trusted GitHub API root; use GITHUB_API_URL "
            "or a loopback server"
        )
    return root


def api_root(env=None):
    """Return a validated API root.

    GitHub.com uses https://api.github.com. GHES installations use the value
    in GITHUB_API_URL (for example https://ghe.example.com/api/v3). HTTP is
    accepted only for loopback hosts so the test suite can use a local mock.
    """
    env = os.environ if env is None else env
    value = env.get("API_URL") or env.get("GITHUB_API_URL") or DEFAULT_API_ROOT
    return validate_api_root(value, env)


def _retry_after_seconds(headers, now_epoch):
    value = headers.get("Retry-After") if headers else None
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return 10**9
    try:
        seconds = Decimal(text)
    except (InvalidOperation, ValueError):
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError, OverflowError):
            return 10**9
        if when.tzinfo is None:
            when = when.replace(tzinfo=dt.timezone.utc)
        now = dt.datetime.fromtimestamp(now_epoch, dt.timezone.utc)
        seconds = Decimal(str((when - now).total_seconds()))
    if not seconds.is_finite() or seconds < 0:
        # An invalid instruction must not cause an earlier retry.
        return 10**9
    return math.ceil(seconds)


def _rate_limit_reset_seconds(headers, now_epoch):
    if not headers:
        return None
    remaining = headers.get("X-RateLimit-Remaining")
    reset = headers.get("X-RateLimit-Reset")
    if remaining is None or str(remaining).strip() != "0" or reset is None:
        return None
    try:
        reset_epoch = int(str(reset).strip())
    except (TypeError, ValueError):
        return None
    return max(0, reset_epoch - int(now_epoch))


def _is_retryable_status(status, headers, now_epoch):
    if status in (408, 425, 429, 500, 502, 503, 504):
        return True
    if status == 403:
        # A 403 can mean either "no permission" or "rate limited". Only the
        # latter is transient.
        return (
            _rate_limit_reset_seconds(headers, now_epoch) is not None
            or _retry_after_seconds(headers, now_epoch) is not None
        )
    return False


def _sleep_for_retry(attempt, headers, now_epoch):
    retry_after = _retry_after_seconds(headers, now_epoch)
    if retry_after is not None:
        return retry_after
    reset = _rate_limit_reset_seconds(headers, now_epoch)
    if reset is not None:
        return reset
    return 2 ** (attempt - 1)


def _remaining_seconds(budget):
    # `request` normalizes the budget to a Deadline before the retry loop.
    return budget.remaining()


def _has_continuation(headers):
    """Return True when a response advertises further pages."""
    if not headers:
        return False
    link = headers.get("Link")
    if link and 'rel="next"' in str(link).replace("rel=next", 'rel="next"'):
        return True
    # The enhanced billing endpoint is not paginated; any next-page hint means
    # the report we received is incomplete and must not be treated as a total.
    return headers.get("X-Next-Page") not in (None, "")


def _read_bounded(response, deadline, chunk_size=64 * 1024, limit=MAX_RESPONSE_BYTES):
    """Read a response body under a wall-clock deadline.

    A socket timeout bounds each individual read, but a server that trickles
    bytes forever can keep a single ``read`` alive past the request budget.
    Reading bounded chunks and checking the shared deadline between chunks
    caps the total duration for slow-streaming responses.
    """
    # `read1` returns as soon as some bytes are available instead of trying to
    # fill the whole buffer, so the deadline is checked frequently even when a
    # server trickles the body.
    read_chunk = getattr(response, "read1", None) or response.read
    chunks = []
    total = 0
    while True:
        if deadline is not None and deadline.remaining() <= 0:
            raise BillingError("request-timeout")
        chunk = read_chunk(min(chunk_size, limit + 1 - total))
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise BillingError("response-too-large")
        chunks.append(chunk)
    return b"".join(chunks)


def request(
    token,
    path,
    *,
    budget=None,
    opener=None,
    root=None,
    allow_pagination=False,
    clock=time.monotonic,
    sleep=time.sleep,
    max_attempts=MAX_ATTEMPTS,
    timeout=REQUEST_TIMEOUT_SECONDS,
):
    """Read a GitHub API resource with bounded retries and a total time budget.

    The token is only ever sent in an Authorization header to the configured
    API root. Redirects are rejected and response bodies are bounded. The
    billing report is not paginated, so a Link header there is treated as an
    incomplete response unless the caller explicitly allows pagination.
    """
    if not isinstance(path, str) or not path.startswith("/") or len(path) > 2048:
        raise BillingError("invalid-request-path")
    if any(ch in path for ch in "\r\n\t "):
        raise BillingError("invalid-request-path")
    if token is not None and not isinstance(token, str):
        raise BillingError("invalid-credentials")
    if token and (
        not token.isascii() or "\r" in token or "\n" in token or len(token) > 4096
    ):
        raise BillingError("invalid-credentials")
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int):
        raise BillingError("invalid-request-configuration")
    if max_attempts < 1 or max_attempts > 10:
        raise BillingError("invalid-request-configuration")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise BillingError("invalid-request-configuration")
    if not math.isfinite(float(timeout)) or timeout <= 0:
        raise BillingError("invalid-request-configuration")
    if budget is None:
        budget = Deadline(REQUEST_BUDGET_SECONDS, clock=clock)
    elif not isinstance(budget, Deadline):
        if isinstance(budget, bool) or not isinstance(budget, (int, float)):
            raise BillingError("invalid-request-configuration")
        if not math.isfinite(float(budget)) or budget <= 0:
            raise BillingError("invalid-request-configuration")
        budget = Deadline(float(budget), clock=clock)

    root = validate_api_root(root) if root is not None else api_root()
    opener = opener or urllib.request.build_opener(NoRedirect())
    last_reason = "network-error"
    for attempt in range(1, max_attempts + 1):
        remaining = _remaining_seconds(budget)
        if remaining <= 0:
            raise BillingError("request-timeout")
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": USER_AGENT,
        }
        if token:
            headers["Authorization"] = "Bearer " + token
        req = urllib.request.Request(root + path, headers=headers)
        try:
            with opener.open(req, timeout=min(float(timeout), remaining)) as response:
                status = getattr(response, "status", 200)
                response_headers = response.headers
                if status != 200:
                    raise BillingError("http-%s" % status)
                if not allow_pagination and _has_continuation(response_headers):
                    raise BillingError("unexpected-pagination")
                declared = (
                    response_headers.get("Content-Length") if response_headers else None
                )
                if declared is not None:
                    try:
                        if int(declared) > MAX_RESPONSE_BYTES:
                            raise BillingError("response-too-large")
                    except ValueError:
                        pass
                raw = _read_bounded(response, budget)
                return _decode_json(raw)
        except urllib.error.HTTPError as exc:
            status = exc.code
            response_headers = exc.headers
            with contextlib.suppress(Exception):
                exc.close()
            last_reason = "http-%s" % status
            if not _is_retryable_status(status, response_headers, time.time()):
                raise BillingError(last_reason) from None
            if attempt >= max_attempts:
                raise BillingError(last_reason) from None
            delay = _sleep_for_retry(attempt, response_headers, time.time())
            remaining = _remaining_seconds(budget)
            if delay >= remaining:
                raise BillingError("request-timeout") from None
            sleep(delay)
        except BillingError:
            raise
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError):
            last_reason = "network-error"
            if attempt >= max_attempts:
                raise BillingError(last_reason) from None
            delay = _sleep_for_retry(attempt, None, time.time())
            remaining = _remaining_seconds(budget)
            if delay >= remaining:
                raise BillingError("request-timeout") from None
            sleep(delay)
    raise BillingError(last_reason)


def amount(value, name="amount"):
    """Return a finite, non-negative Decimal without accepting booleans."""
    if isinstance(value, bool) or value is None:
        raise ValueError("Invalid %s" % name)
    if isinstance(value, str):
        if not value.strip() or len(value) > 64:
            raise ValueError("Invalid %s" % name)
        value = value.strip()
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Invalid %s" % name) from None
    if not number.is_finite() or number < 0 or number > MAX_AMOUNT:
        raise ValueError("Invalid %s" % name)
    return number


def select(used, allowance, threshold):
    used, allowance, threshold = (
        amount(used, "used"),
        amount(allowance, "allowance"),
        amount(threshold, "threshold"),
    )
    if allowance <= 0 or not 0 < threshold <= 100:
        raise ValueError("Invalid allowance or threshold")
    return used * 100 >= allowance * threshold


def adaptive_ttl(used, allowance, threshold, ttl):
    """Cap cache lifetime near the switching threshold.

    At or above the threshold, a cached "fallback" decision is safe for the
    configured maximum because fallback is already the correct answer. The
    short bands below the threshold reduce the chance of using a stale
    GitHub-hosted decision immediately before the switch.
    """
    used, allowance, threshold = (
        amount(used, "used"),
        amount(allowance, "allowance"),
        amount(threshold, "threshold"),
    )
    if allowance <= 0 or not 0 < threshold <= 100:
        raise ValueError("Invalid allowance or threshold")
    if isinstance(ttl, bool) or not isinstance(ttl, int) or not 0 <= ttl <= 3600:
        raise ValueError("Invalid TTL")
    percent = used * 100 / allowance
    if percent >= threshold:
        return ttl
    if percent >= min(Decimal(98), threshold - 1):
        return 0
    if percent >= min(Decimal(90), threshold - 5):
        return min(ttl, 60)
    return ttl


_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,127}\Z")
_GROUP_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.:/+-]{0,127}\Z")


def label(value):
    """Validate a single runner label."""
    if not isinstance(value, str) or not _LABEL_RE.fullmatch(value):
        raise ConfigurationError(
            "runner labels must be simple, non-empty labels without spaces"
        )
    return value


def group_name(value):
    """Validate a runner group name. Groups may contain spaces."""
    if not isinstance(value, str) or not _GROUP_RE.fullmatch(value):
        raise ConfigurationError(
            "runner group names must be non-empty and must not contain "
            "quotes or newlines"
        )
    return value


def runner_spec(value):
    """Validate a runs-on value.

    A single label is returned unchanged for backward compatibility. A JSON
    array or a JSON object with `group`/`labels` is accepted so it can be used
    with `fromJSON()` in downstream jobs. Newlines and other output-injection
    characters are rejected.
    """
    if not isinstance(value, str):
        raise ConfigurationError("runner labels must be strings")
    value = value.strip()
    if not value or len(value) > 2048:
        raise ConfigurationError("runner labels must be non-empty")
    if value.startswith("["):
        try:
            parsed = json.loads(value)
        except ValueError:
            raise ConfigurationError("runner JSON array is invalid") from None
        if not isinstance(parsed, list) or not 1 <= len(parsed) <= 20:
            raise ConfigurationError("runner JSON array must contain 1-20 labels")
        labels = [label(item) for item in parsed]
        return json.dumps(labels, separators=(",", ":"))
    if value.startswith("{"):
        try:
            parsed = json.loads(value)
        except ValueError:
            raise ConfigurationError("runner JSON object is invalid") from None
        if not isinstance(parsed, dict) or not parsed:
            raise ConfigurationError("runner JSON object must not be empty")
        unknown = set(parsed) - {"group", "labels"}
        if unknown:
            raise ConfigurationError("runner JSON object accepts only group and labels")
        result = {}
        if "group" in parsed:
            result["group"] = group_name(parsed["group"])
        if "labels" in parsed:
            labels = parsed["labels"]
            if isinstance(labels, str):
                result["labels"] = label(labels)
            elif isinstance(labels, list) and 1 <= len(labels) <= 20:
                result["labels"] = [label(item) for item in labels]
            else:
                raise ConfigurationError(
                    "runner labels must be a label or an array of 1-20 labels"
                )
        if not result:
            raise ConfigurationError("runner JSON object must contain group or labels")
        return json.dumps(result, separators=(",", ":"))
    return label(value)


def normalize_sku(value):
    if not isinstance(value, str):
        raise BillingError("invalid-sku")
    value = value.strip()
    if not value or len(value) > 128 or any(ch in value for ch in "\r\n\t"):
        raise BillingError("invalid-sku")
    normalized = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    if not normalized or len(normalized) > 128:
        raise BillingError("invalid-sku")
    return normalized


def sku_classes(overrides=None):
    """Return the effective SKU classification map.

    Values are `included` (counts toward included compute), `public-free`
    (counts only for private/internal repositories), or `excluded` (ignored).

    `paid` is a deprecated alias for `excluded`. Older releases accepted
    `paid` but never counted it toward included compute, so mapping it to
    `included` now would silently over-count. Use `included` explicitly for
    SKUs that draw from the included amount.
    """
    classes = dict(DEFAULT_SKU_CLASSES)
    if overrides is None:
        return classes
    if not isinstance(overrides, dict) or len(overrides) > MAX_SKU_MAPPING_ENTRIES:
        raise ConfigurationError("SKU_CLASSES must be a JSON object")
    seen = {}
    for key, value in overrides.items():
        if not isinstance(key, str) or not key or len(key) > 128:
            raise ConfigurationError("SKU_CLASSES keys must be short SKU names")
        if not isinstance(value, str):
            raise ConfigurationError(
                "SKU_CLASSES values must be included, public-free, or excluded"
            )
        classification = value.strip().lower()
        classification = SKU_CLASS_ALIASES.get(classification, classification)
        if classification not in SKU_CLASS_VALUES:
            raise ConfigurationError(
                "SKU_CLASSES values must be included, public-free, or excluded"
            )
        normalized = normalize_sku(key)
        if normalized in seen and seen[normalized] != classification:
            raise ConfigurationError(
                "SKU_CLASSES contains conflicting aliases for %s" % normalized
            )
        seen[normalized] = classification
        classes[normalized] = classification
    return classes


def classify_sku(sku, classes):
    try:
        normalized = normalize_sku(sku)
    except BillingError:
        raise UnknownSKUError("invalid-sku") from None
    if normalized not in classes:
        raise UnknownSKUError("unknown-sku")
    classification = classes[normalized]
    if classification not in SKU_CLASS_VALUES:
        raise BillingError("invalid-sku-class")
    return classification


def _parse_row_date(value):
    if not isinstance(value, str) or len(value) < 10:
        raise BillingError("invalid-billing-date")
    text = value[:10]
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        raise BillingError("invalid-billing-date") from None


# GitHub repository names may contain dots anywhere, including a leading dot
# (the special `.github` repository). A name may not be exactly `.` or `..`.
_REPO_NAME = r"(?!(?:\.|\.\.)\Z)[A-Za-z0-9_.-]{1,100}"
_REPO_RE = re.compile(_REPO_NAME + r"(?:/" + _REPO_NAME + r")?\Z")


def _repo_key(value):
    """Validate and normalise a repository name from a billing row.

    Returns an empty string when the field is absent, which is valid because
    the billing schema makes repositoryName optional.
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        raise BillingError("malformed-response")
    value = value.strip()
    if not value:
        return ""
    if len(value) > 201 or not _REPO_RE.fullmatch(value):
        raise BillingError("malformed-response")
    return value.lower()


def _repo_full_name(value):
    if not isinstance(value, str):
        raise BillingError("malformed-visibility-response")
    value = value.strip()
    if len(value) > 201 or "/" not in value or not _REPO_RE.fullmatch(value):
        raise BillingError("malformed-visibility-response")
    owner, name = value.split("/", 1)
    return owner.lower(), name.lower()


def _validate_row_amounts(row):
    try:
        quantity = amount(row.get("quantity"), "quantity")
        price = amount(row.get("pricePerUnit"), "price per unit")
        gross = amount(row.get("grossAmount"), "gross amount")
        discount = amount(row.get("discountAmount"), "discount amount")
        net = amount(row.get("netAmount"), "net amount")
    except ValueError:
        raise BillingError("invalid-billing-amount") from None
    if discount > gross + Decimal("0.01"):
        raise BillingError("invalid-billing-amount")
    if net > gross + Decimal("0.01"):
        raise BillingError("invalid-billing-amount")
    if abs((gross - discount) - net) > Decimal("0.01"):
        raise BillingError("invalid-billing-amount")
    # Keep the values alive for callers that want to inspect them in a
    # debugger; they are deliberately not written anywhere.
    return quantity, price, gross, discount, net


def _row_is_counted(row, today, classes, expected_organization):
    """Validate one row and return (counted, public_free, repository)."""
    product = row.get("product")
    if not isinstance(product, str) or not product.strip():
        raise BillingError("malformed-response")
    product_key = product.strip().lower()
    if product_key not in ("actions", "sandbox"):
        return False, False, ""

    sku = row.get("sku")
    unit_type = row.get("unitType")
    organization = row.get("organizationName")
    if not isinstance(sku, str) or not sku.strip():
        raise BillingError("malformed-response")
    if not isinstance(unit_type, str) or not unit_type.strip():
        raise BillingError("malformed-response")
    if not isinstance(organization, str) or not organization.strip():
        raise BillingError("malformed-response")
    if expected_organization and (
        organization.strip().lower() != expected_organization.lower()
    ):
        raise BillingError("unexpected-organization")

    date = _parse_row_date(row.get("date"))
    if date.year != today.year or date.month != today.month or date > today:
        raise BillingError("unexpected-billing-date")

    classification = classify_sku(sku, classes)
    if classification == CLASS_EXCLUDED:
        return False, False, ""
    if product_key == "actions" and unit_type.strip().lower() not in (
        "minute",
        "minutes",
    ):
        raise BillingError("unexpected-unit-type")
    repository = _repo_key(row.get("repositoryName"))
    _validate_row_amounts(row)
    return True, classification == CLASS_PUBLIC_FREE, repository


def used_compute(
    report,
    today,
    classes=None,
    public_repositories=None,
    expected_organization=None,
):
    """Sum eligible included-compute cost for the current UTC month.

    `grossAmount` is the list-price cost GitHub says draws from the included
    compute amount. `discountAmount` also includes free public-repository and
    self-hosted usage, so amount fields alone cannot identify public rows;
    repository visibility is used for standard runners instead.
    """
    if not isinstance(report, dict):
        raise BillingError("malformed-response")
    rows = report.get("usageItems")
    if not isinstance(rows, list):
        raise BillingError("malformed-response")
    if len(rows) > 100000:
        raise BillingError("response-too-large")
    if not isinstance(today, dt.date):
        raise BillingError("invalid-billing-date")
    classes = DEFAULT_SKU_CLASSES if classes is None else classes
    if public_repositories is None:
        public = frozenset()
    elif isinstance(public_repositories, (set, frozenset)):
        public = public_repositories
    else:
        public = frozenset(public_repositories)
    total = Decimal(0)
    for row in rows:
        if not isinstance(row, dict):
            raise BillingError("malformed-response")
        counted, public_free, repository = _row_is_counted(
            row, today, classes, expected_organization
        )
        if not counted:
            continue
        if public_free and repository and repository in public:
            continue
        try:
            gross = amount(row.get("grossAmount"), "gross amount")
        except ValueError:
            raise BillingError("invalid-billing-amount") from None
        total += gross
        if total > MAX_AMOUNT:
            raise BillingError("invalid-billing-amount")
    return total


def needs_visibility(report, classes):
    """Return True when a countable public-free row names a repository."""
    if not isinstance(report, dict):
        return True
    rows = report.get("usageItems")
    if not isinstance(rows, list):
        return True
    for row in rows:
        if not isinstance(row, dict):
            return True
        product = row.get("product")
        sku = row.get("sku")
        if not isinstance(product, str) or not isinstance(sku, str):
            return True
        product_key = product.strip().lower()
        if product_key not in ("actions", "sandbox"):
            continue
        try:
            classification = classify_sku(sku, classes)
        except BillingError:
            return True
        if classification != CLASS_PUBLIC_FREE:
            continue
        repository = row.get("repositoryName")
        if repository is None:
            continue
        if not isinstance(repository, str):
            return True
        if repository.strip():
            return True
    return False


def public_repositories(
    org,
    token="",
    *,
    api=None,
    budget=None,
    max_pages=MAX_PUBLIC_REPO_PAGES,
):
    """Return public repository names for an organization.

    The list endpoint is public data. A token is used when available to avoid
    the low anonymous rate limit. Names are returned both bare and as
    `owner/name` because the billing report has used both forms.
    """
    api = api or request
    names = set()
    for page in range(1, max_pages + 1):
        path = "/orgs/%s/repos?type=public&per_page=%d&page=%d" % (
            urllib.parse.quote(org, safe=""),
            PUBLIC_REPO_PAGE_SIZE,
            page,
        )
        try:
            items = api(token, path, budget=budget, allow_pagination=True)
        except BillingError:
            raise
        except Exception:
            raise BillingError("repository-visibility-unavailable") from None
        if not isinstance(items, list):
            raise BillingError("malformed-visibility-response")
        for item in items:
            if not isinstance(item, dict):
                raise BillingError("malformed-visibility-response")
            name = item.get("name")
            full_name = item.get("full_name")
            private = item.get("private")
            if private is not False:
                raise BillingError("malformed-visibility-response")
            if not isinstance(name, str) or not name.strip():
                raise BillingError("malformed-visibility-response")
            owner, full_short = _repo_full_name(full_name)
            if owner != org.lower() or full_short != name.strip().lower():
                raise BillingError("malformed-visibility-response")
            names.add(_repo_key(name))
            names.add(_repo_key(full_name))
        if len(items) < PUBLIC_REPO_PAGE_SIZE:
            return frozenset(name for name in names if name)
    raise BillingError("repository-visibility-too-large")


def config_digest(
    org,
    month,
    allowance,
    threshold,
    ttl,
    github_runner,
    fallback_runner,
    classes,
    override="auto",
    api_root_value=None,
):
    identity = {
        "version": CACHE_VERSION,
        "org": org.lower(),
        "month": month,
        "allowance": str(amount(allowance, "allowance")),
        "threshold": str(amount(threshold, "threshold")),
        "ttl": ttl,
        "github_runner": github_runner,
        "fallback_runner": fallback_runner,
        "sku_classes": dict(sorted(classes.items())),
        "override": override,
        "api_root": api_root_value or DEFAULT_API_ROOT,
    }
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def cache_identity(
    org,
    month,
    allowance,
    threshold,
    ttl,
    github_runner,
    fallback_runner,
    classes,
    override="auto",
    api_root_value=None,
):
    return {
        "version": CACHE_VERSION,
        "month": month,
        "config": config_digest(
            org,
            month,
            allowance,
            threshold,
            ttl,
            github_runner,
            fallback_runner,
            classes,
            override,
            api_root_value,
        ),
    }


def cache_prefix(identity):
    return "runner-fallback-v%d-%s-%s-" % (
        CACHE_VERSION,
        identity["config"][:32],
        identity["month"],
    )


def cache_key(identity, run_id="0", run_attempt="1"):
    run_id = str(run_id)
    run_attempt = str(run_attempt)
    if not re.fullmatch(r"[0-9]{1,30}", run_id):
        run_id = "0"
    if not re.fullmatch(r"[0-9]{1,10}", run_attempt):
        run_attempt = "1"
    return "%s%s-%s-%s-%s" % (
        cache_prefix(identity),
        run_id,
        run_attempt,
        os.getpid(),
        time.time_ns(),
    )


_CACHE_KEYS = frozenset(("version", "month", "config", "observed", "fallback", "ttl"))


def _cache_is_valid(path, identity, now, configured_ttl):
    try:
        stat = path.stat()
        if not path.is_file() or stat.st_size <= 0 or stat.st_size > CACHE_MAX_BYTES:
            return None
        with path.open("r", encoding="utf-8") as handle:
            raw = handle.read(CACHE_MAX_BYTES + 1)
        if len(raw) > CACHE_MAX_BYTES:
            return None
        cached = json.loads(raw, parse_constant=_reject_json_constant)
        if not isinstance(cached, dict) or set(cached) != _CACHE_KEYS:
            return None
        if type(cached["version"]) is not int or cached["version"] != CACHE_VERSION:
            return None
        if cached["month"] != identity["month"]:
            return None
        if (
            not isinstance(cached["config"], str)
            or cached["config"] != identity["config"]
        ):
            return None
        fallback = cached["fallback"]
        observed = cached["observed"]
        cached_ttl = cached["ttl"]
        if type(fallback) is not bool:
            return None
        if isinstance(observed, bool) or not isinstance(observed, (int, float)):
            return None
        if not math.isfinite(float(observed)):
            return None
        if isinstance(cached_ttl, bool) or not isinstance(cached_ttl, int):
            return None
        if not 0 < cached_ttl <= configured_ttl or cached_ttl > 3600:
            return None
        age = now.timestamp() - float(observed)
        if age < 0 or age >= configured_ttl or age >= cached_ttl:
            return None
        return fallback
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        ArithmeticError,
        OverflowError,
        RecursionError,
    ):
        return None


def _write_cache(path, identity, now, fallback, ttl):
    if ttl <= 0:
        return False
    payload = json.dumps(
        {
            "version": CACHE_VERSION,
            "month": identity["month"],
            "config": identity["config"],
            "observed": now.timestamp(),
            "fallback": bool(fallback),
            "ttl": int(ttl),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    if len(payload.encode("utf-8")) > CACHE_MAX_BYTES:
        return False
    temp_name = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
        except Exception:
            with contextlib.suppress(OSError):
                os.close(fd)
            raise
        os.replace(temp_name, path)
        temp_name = None
        return True
    except OSError:
        return False
    finally:
        if temp_name is not None:
            with contextlib.suppress(OSError):
                os.unlink(temp_name)


def decide(
    org,
    token,
    allowance,
    threshold,
    github,
    fallback,
    ttl,
    path,
    now=None,
    api=request,
    sku_classes_override=None,
    override="auto",
    visibility_token="",
    visibility_api=None,
    api_root_value=None,
    budget_seconds=REQUEST_BUDGET_SECONDS,
):
    """Return a Decision without leaking credentials or billing data."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if not isinstance(now, dt.datetime) or now.tzinfo is None:
        raise ConfigurationError("now must be timezone-aware")
    today = now.astimezone(dt.timezone.utc).date()
    month = today.strftime("%Y-%m")
    if not isinstance(org, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", org
    ):
        raise ConfigurationError("organization must be a valid organization login")
    github = runner_spec(github)
    fallback = runner_spec(fallback)
    if github == fallback:
        raise ConfigurationError("github-runner and fallback-runner must differ")
    if isinstance(ttl, bool) or not isinstance(ttl, int) or not 0 <= ttl <= 3600:
        raise ConfigurationError("cache-ttl must be an integer from 0 to 3600")
    if not isinstance(override, str) or override not in ("auto", "github", "fallback"):
        raise ConfigurationError("override must be auto, github, or fallback")
    if not isinstance(token, str) or not isinstance(visibility_token, str):
        raise ConfigurationError("credentials must be strings")
    if token and (
        not token.isascii() or "\r" in token or "\n" in token or len(token) > 4096
    ):
        raise ConfigurationError("billing token is invalid")
    if visibility_token and (
        not visibility_token.isascii()
        or "\r" in visibility_token
        or "\n" in visibility_token
        or len(visibility_token) > 4096
    ):
        raise ConfigurationError("visibility token is invalid")
    if isinstance(budget_seconds, bool) or not isinstance(budget_seconds, (int, float)):
        raise ConfigurationError("request budget must be a number")
    if not math.isfinite(float(budget_seconds)) or not (
        0 < float(budget_seconds) <= MAX_REQUEST_BUDGET_SECONDS
    ):
        raise ConfigurationError("request budget must be positive")
    try:
        select(0, allowance, threshold)
    except ValueError:
        raise ConfigurationError(
            "included-compute must be positive and threshold must be greater "
            "than 0 and at most 100"
        ) from None
    try:
        classes = sku_classes(sku_classes_override)
    except (ConfigurationError, BillingError, ValueError):
        raise ConfigurationError("SKU_CLASSES is invalid") from None

    api_root_value = validate_api_root(api_root_value) if api_root_value else api_root()
    billing_api = api
    if billing_api is request:
        billing_api = functools.partial(request, root=api_root_value)
    if visibility_api is None:
        visibility_api = billing_api
    elif visibility_api is request:
        visibility_api = functools.partial(request, root=api_root_value)

    if override == "github":
        return Decision(github, "override", False, "manual-override")
    if override == "fallback":
        return Decision(fallback, "override", False, "manual-override")

    identity = cache_identity(
        org,
        month,
        allowance,
        threshold,
        ttl,
        github,
        fallback,
        classes,
        override,
        api_root_value,
    )
    if token and ttl:
        cached = _cache_is_valid(Path(path), identity, now, ttl)
        if cached is not None:
            return Decision(fallback if cached else github, "cache", False, "")

    if not token:
        return Decision(fallback, "billing-unavailable", False, "missing-credentials")

    deadline = Deadline(budget_seconds)
    billing_path = "/organizations/%s/settings/billing/usage?year=%d&month=%d" % (
        urllib.parse.quote(org, safe=""),
        today.year,
        today.month,
    )
    try:
        report = billing_api(token, billing_path, budget=deadline)
        if needs_visibility(report, classes):
            public = public_repositories(
                org,
                visibility_token or token,
                api=visibility_api,
                budget=deadline,
            )
        else:
            public = frozenset()
        used = used_compute(report, today, classes, public, org)
        use_fallback = select(used, allowance, threshold)
        effective_ttl = adaptive_ttl(used, allowance, threshold, ttl)
    except BillingError as exc:
        return Decision(fallback, "billing-unavailable", False, exc.reason)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ArithmeticError,
        OverflowError,
        RecursionError,
    ):
        return Decision(fallback, "billing-unavailable", False, "malformed-response")

    cacheable = False
    if ttl and effective_ttl > 0:
        cacheable = _write_cache(Path(path), identity, now, use_fallback, effective_ttl)
    elif ttl:
        # Never publish an entry with an effective TTL of zero, and remove a
        # restored stale file so it cannot be republished after a failed write.
        with contextlib.suppress(OSError):
            Path(path).unlink(missing_ok=True)
    return Decision(fallback if use_fallback else github, "live", cacheable, "")


def _required(env, name):
    value = env.get(name)
    if value is None or value == "":
        raise ConfigurationError("%s is required" % name)
    return value


def _int_env(env, name, default=None, minimum=None, maximum=None):
    raw = env.get(name)
    if raw is None or raw == "":
        if default is None:
            raise ConfigurationError("%s is required" % name)
        return default
    try:
        if isinstance(raw, bool) or not re.fullmatch(
            r"-?[0-9]{1,10}", str(raw).strip()
        ):
            raise ValueError
        value = int(str(raw).strip())
    except ValueError:
        raise ConfigurationError("%s must be an integer" % name) from None
    if minimum is not None and value < minimum:
        raise ConfigurationError("%s must be at least %d" % (name, minimum))
    if maximum is not None and value > maximum:
        raise ConfigurationError("%s must be at most %d" % (name, maximum))
    return value


def _sku_classes_env(env):
    raw = env.get("SKU_CLASSES", "")
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        raise ConfigurationError("SKU_CLASSES must be valid JSON") from None
    if not isinstance(parsed, dict):
        raise ConfigurationError("SKU_CLASSES must be a JSON object")
    return parsed


def _read_config(env, mode):
    if mode not in ("select", "cache-key"):
        raise ConfigurationError("invalid mode")
    org = _required(env, "TARGET_ORG")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", org):
        raise ConfigurationError("TARGET_ORG must be a valid organization login")
    allowance = _required(env, "ALLOWANCE")
    threshold = env.get("THRESHOLD", "99")
    ttl = _int_env(env, "CACHE_TTL", 300, 0, 3600)
    request_budget = _int_env(
        env,
        "REQUEST_BUDGET",
        int(REQUEST_BUDGET_SECONDS),
        MIN_REQUEST_BUDGET_SECONDS,
        MAX_REQUEST_BUDGET_SECONDS,
    )
    github = runner_spec(_required(env, "GITHUB_RUNNER"))
    fallback = runner_spec(_required(env, "FALLBACK_RUNNER"))
    if github == fallback:
        raise ConfigurationError("github-runner and fallback-runner must differ")
    override = env.get("OVERRIDE", "auto")
    if override not in ("auto", "github", "fallback"):
        raise ConfigurationError("OVERRIDE must be auto, github, or fallback")
    try:
        select(0, allowance, threshold)
    except ValueError:
        raise ConfigurationError(
            "ALLOWANCE must be a positive USD amount and THRESHOLD must be "
            "greater than 0 and at most 100"
        ) from None
    try:
        classes = sku_classes(_sku_classes_env(env))
    except (ConfigurationError, BillingError, ValueError):
        raise ConfigurationError("SKU_CLASSES is invalid") from None
    token = env.get("BILLING_TOKEN", "")
    if not isinstance(token, str):
        raise ConfigurationError("BILLING_TOKEN is invalid")
    token = token.strip()
    if token and (
        not token.isascii() or "\r" in token or "\n" in token or len(token) > 4096
    ):
        raise ConfigurationError("BILLING_TOKEN is invalid")
    visibility_token = env.get("VISIBILITY_TOKEN", "")
    if not isinstance(visibility_token, str):
        raise ConfigurationError("VISIBILITY_TOKEN is invalid")
    visibility_token = visibility_token.strip()
    if visibility_token and (
        not visibility_token.isascii()
        or "\r" in visibility_token
        or "\n" in visibility_token
        or len(visibility_token) > 4096
    ):
        raise ConfigurationError("VISIBILITY_TOKEN is invalid")
    api_root_value = api_root(env)
    result = {
        "org": org,
        "token": token,
        "allowance": allowance,
        "threshold": threshold,
        "ttl": ttl,
        "request_budget": request_budget,
        "github": github,
        "fallback": fallback,
        "override": override,
        "classes": classes,
        "api_root": api_root_value,
        "visibility_token": visibility_token,
    }
    if mode == "select":
        result["cache_file"] = Path(_required(env, "CACHE_FILE"))
    result["output"] = Path(_required(env, "GITHUB_OUTPUT"))
    return result


def _write_output(path, values):
    with path.open("a", encoding="utf-8") as handle:
        for key, value in values.items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                raise ConfigurationError("output key is invalid")
            text = str(value)
            if "\n" in text or "\r" in text:
                raise ConfigurationError("output values must not contain newlines")
            handle.write("%s=%s\n" % (key, text))


def _warning_for(reason):
    if reason == "missing-credentials":
        return "Billing token not provided; selected fallback runner."
    if reason in ("http-401", "http-403"):
        return "Billing API rejected the credentials; selected fallback runner."
    if reason == "network-error":
        return "Billing API unreachable; selected fallback runner."
    if reason == "request-timeout":
        return "Billing API timed out; selected fallback runner."
    if reason in ("unknown-sku", "invalid-sku"):
        return (
            "Unknown Actions SKU in the billing report; selected fallback runner. "
            "Add it to SKU_CLASSES or upgrade the action."
        )
    if reason.startswith("repository-visibility"):
        return "Could not read repository visibility; selected fallback runner."
    return "Billing information unavailable (%s); selected fallback runner." % reason


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    env = os.environ
    try:
        if argv == ["--version"]:
            print(VERSION)
            return 0
        if argv and argv != ["--cache-key"]:
            raise ConfigurationError("unknown argument")
        mode = "cache-key" if argv == ["--cache-key"] else "select"
        config = _read_config(env, mode)
        today = dt.datetime.now(dt.timezone.utc).date()
        month = today.strftime("%Y-%m")
        identity = cache_identity(
            config["org"],
            month,
            config["allowance"],
            config["threshold"],
            config["ttl"],
            config["github"],
            config["fallback"],
            config["classes"],
            config["override"],
            config["api_root"],
        )
        if mode == "cache-key":
            _write_output(
                config["output"],
                {
                    "prefix": cache_prefix(identity),
                    "key": cache_key(
                        identity,
                        env.get("GITHUB_RUN_ID", "0"),
                        env.get("GITHUB_RUN_ATTEMPT", "1"),
                    ),
                },
            )
            return 0
        decision = decide(
            config["org"],
            config["token"],
            config["allowance"],
            config["threshold"],
            config["github"],
            config["fallback"],
            config["ttl"],
            config["cache_file"],
            sku_classes_override=_sku_classes_env(env),
            override=config["override"],
            visibility_token=config["visibility_token"],
            api_root_value=config["api_root"],
            budget_seconds=config["request_budget"],
        )
        _write_output(
            config["output"],
            {
                "runner": decision.runner,
                "source": decision.source,
                "reason": decision.reason,
                "cacheable": "true" if decision.cacheable else "false",
            },
        )
        if decision.source == "billing-unavailable":
            print("::warning::" + _warning_for(decision.reason))
        elif decision.source == "override":
            print("::notice::Manual override selected the configured runner.")
        else:
            print("Runner selection completed: %s" % decision.source)
        return 0
    except ConfigurationError as exc:
        print("::error::Invalid selector configuration: %s" % exc)
        return 1
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ArithmeticError,
        OverflowError,
        RecursionError,
    ) as exc:
        print("::error::Selector failure (%s)." % type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
