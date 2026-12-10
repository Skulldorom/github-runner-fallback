"""Deterministic local GitHub API mock used by the integration tests."""

import argparse
import json
import re
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

FIXTURES = Path(__file__).resolve().parent / "fixtures"

# organization -> (usage fixture, public repositories fixture, rewrite dates)
SCENARIOS = {
    "example-below": ("usage_below.json", None, True),
    "example-above": ("usage_above.json", None, True),
    "example-public": ("usage_public.json", "public_repos.json", True),
    "example-larger": ("usage_larger_public.json", "public_repos_larger.json", True),
    "example-visibility-fail": ("usage_public_fail.json", None, True),
    "example-malformed": ("usage_malformed.json", None, True),
    "example-unknown": ("usage_unknown_sku.json", None, True),
    "example-prior": ("usage_prior_month.json", None, False),
    "example-empty": ("usage_empty.json", None, True),
    "example-sandbox": ("usage_sandbox.json", None, True),
}


def _load(name):
    with (FIXTURES / name).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _rewrite_dates(report, year, month):
    for row in report.get("usageItems", []):
        if not isinstance(row, dict):
            continue
        value = row.get("date")
        if not isinstance(value, str) or len(value) < 10:
            continue
        try:
            day = int(value[8:10])
        except ValueError:
            day = 1
        day = min(max(day, 1), 28)
        row["date"] = "%04d-%02d-%02d" % (year, month, day)
    return report


class Handler(BaseHTTPRequestHandler):
    server_version = "runner-fallback-mock/1.0"

    def log_message(self, fmt, *args):
        if getattr(self.server, "quiet", False):
            return
        super().log_message(fmt, *args)

    def _send(self, status, payload):
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlsplit(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        self.server.requests.append({"path": path, "query": query})

        if path == "/health":
            return self._send(200, {"ok": True})

        match = re.fullmatch(r"/organizations/([^/]+)/settings/billing/usage", path)
        if match:
            org = match.group(1).lower()
            if self.headers.get("X-GitHub-Api-Version") != "2022-11-28":
                return self._send(400, {"message": "missing or wrong API version"})
            if self.headers.get("Authorization") != "Bearer test-token":
                return self._send(401, {"message": "bad credentials"})
            scenario = SCENARIOS.get(org)
            if scenario is None:
                return self._send(404, {"message": "unknown organization"})
            usage_name, _, rewrite = scenario
            report = _load(usage_name)
            if rewrite:
                now = datetime.now(timezone.utc)
                try:
                    year = int(query.get("year", [now.year])[0])
                    month = int(query.get("month", [now.month])[0])
                except (TypeError, ValueError):
                    return self._send(400, {"message": "bad date filter"})
                report = _rewrite_dates(report, year, month)
            return self._send(200, report)

        match = re.fullmatch(r"/orgs/([^/]+)/repos", path)
        if match:
            org = match.group(1).lower()
            scenario = SCENARIOS.get(org)
            if scenario is None:
                return self._send(404, {"message": "unknown organization"})
            if org == "example-visibility-fail":
                return self._send(403, {"message": "forbidden"})
            _, public_name, _ = scenario
            if public_name is None:
                return self._send(200, [])
            try:
                page = int(query.get("page", ["1"])[0])
            except (TypeError, ValueError):
                return self._send(400, {"message": "bad page"})
            if page != 1:
                return self._send(200, [])
            return self._send(200, _load(public_name))

        return self._send(404, {"message": "not found"})


class MockServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address):
        super().__init__(address, Handler)
        self.requests = []
        self.quiet = True


def start_server(port=0, host="127.0.0.1"):
    server = MockServer((host, port))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args(argv)
    server = MockServer((args.host, args.port))
    print("listening on http://%s:%d" % (args.host, server.server_port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
