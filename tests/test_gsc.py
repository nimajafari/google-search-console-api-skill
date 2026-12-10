"""Tests for skills/google-search-console-api/scripts/gsc.py.

Standard library only, Python 3.9+. Every test that talks HTTP uses a local mock server, so no
credentials or network access are needed:

    python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import contextlib
import gzip
import importlib.util
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "google-search-console-api" / "scripts" / "gsc.py"

_spec = importlib.util.spec_from_file_location("gsc", SCRIPT)
gsc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gsc)

SITE = "sc-domain:example.com"


# --------------------------------------------------------------------------- mock server

class MockApi:
    """A local HTTP server. `handler(method, path, body, headers)` returns (status, payload) or
    (status, payload, extra_headers). Pass `gzip=True` in extra_headers to gzip the payload."""

    def __init__(self, handler):
        self.handler = handler
        self.requests: list[dict] = []
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _serve(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                body = json.loads(raw) if raw else None
                req = {"method": self.command, "path": self.path, "body": body,
                       "headers": dict(self.headers)}
                api.requests.append(req)
                result = api.handler(self.command, self.path, body, self.headers)
                status, payload = result[0], result[1]
                extra = dict(result[2]) if len(result) > 2 else {}
                data = json.dumps(payload).encode() if payload is not None else b""
                if extra.pop("gzip", False):
                    data = gzip.compress(data)
                    extra["Content-Encoding"] = "gzip"
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    for k, v in extra.items():
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass   # client gave up (timeout tests)

            do_GET = do_POST = do_PUT = do_DELETE = _serve

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.root = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def error(code: int, message: str, reason: str = "", status: str = "") -> dict:
    err: dict = {"code": code, "message": message}
    if reason:
        err["errors"] = [{"domain": "usageLimits", "reason": reason, "message": message}]
    if status:
        err["status"] = status
    return {"error": err}


def rows(n: int, start: int = 0) -> list:
    return [{"keys": [f"q{start + i}"], "clicks": 1, "impressions": 2, "ctr": 0.5, "position": 3.0}
            for i in range(n)]


def run(api: MockApi | None, *argv: str):
    """Run gsc.main in-process. Returns (exit_code, stdout, stderr). Sleeps are skipped."""
    out, err = io.StringIO(), io.StringIO()
    root = api.root if api else "http://127.0.0.1:9"
    with mock.patch.object(gsc, "API_ROOT", root), mock.patch.object(gsc.time, "sleep"), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = gsc.main(list(argv))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


def jsonl(text: str) -> list:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


# --------------------------------------------------------------------------- unit tests

class ParseDayTest(unittest.TestCase):
    def test_forms(self):
        today = gsc.today_pt()
        self.assertEqual(gsc.parse_day("2026-11-14").isoformat(), "2026-11-14")
        self.assertEqual(gsc.parse_day("today"), today)
        self.assertEqual((today - gsc.parse_day("yesterday")).days, 1)
        self.assertEqual((today - gsc.parse_day("today-3")).days, 3)
        self.assertEqual((today - gsc.parse_day("30d")).days, 30)
        self.assertEqual((today - gsc.parse_day("-7d")).days, 7)

    def test_bad(self):
        for bad in ("5", "2026-13-01", "tomorrow"):
            with self.assertRaises(Exception, msg=bad):
                gsc.parse_day(bad)


class ClassifyTest(unittest.TestCase):
    def test_load_quota(self):
        body = json.dumps(error(403, "Search Analytics load quota exceeded", "quotaExceeded"))
        self.assertEqual(gsc.classify(403, body), "quota")

    def test_daily_quota_new_format(self):
        body = json.dumps(error(429, "Quota exceeded for quota metric 'Inspection requests' and "
                                     "limit 'Inspection requests per day per site'",
                                status="RESOURCE_EXHAUSTED"))
        self.assertEqual(gsc.classify(429, body), "quota")

    def test_per_minute_is_rate(self):
        body = json.dumps(error(429, "Quota exceeded for quota metric 'Queries' and limit "
                                     "'Queries per minute per user'", status="RESOURCE_EXHAUSTED"))
        self.assertEqual(gsc.classify(429, body), "rate")

    def test_rate_and_transient_and_fatal(self):
        self.assertEqual(gsc.classify(403, json.dumps(error(403, "slow down", "rateLimitExceeded"))),
                         "rate")
        self.assertEqual(gsc.classify(429, "{}"), "rate")
        self.assertEqual(gsc.classify(503, json.dumps(error(503, "x", "backendError"))), "transient")
        self.assertEqual(gsc.classify(400, json.dumps(error(400, "bad", "invalidParameter"))), "fatal")
        self.assertEqual(gsc.classify(403, json.dumps(error(403, "no", "insufficientPermissions"))),
                         "fatal")


class FilterTest(unittest.TestCase):
    def test_filters_and_lists(self):
        groups = gsc._parse_filters(["page:contains:/blog/", "query:a:b"], ["country:usa,can"])
        self.assertEqual(groups, [{
            "groupType": "and",
            "filters": [{"dimension": "page", "operator": "contains", "expression": "/blog/"},
                        {"dimension": "query", "operator": "equals", "expression": "a:b"}],
            "filterLists": [{"dimension": "country", "expressions": ["usa", "can"]}],
        }])

    def test_same_dimension_in_both_is_rejected(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            gsc._parse_filters(["country:usa"], ["country:usa,can"])
        self.assertEqual(cm.exception.code, gsc.EXIT_USAGE)


class WriterTest(unittest.TestCase):
    def test_csv_without_fixed_columns_keeps_every_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "out.csv")
            w = gsc.Writer("csv", path)
            w.write({"url": "a", "error": "bad"})
            w.write({"url": "b", "verdict": "PASS", "nested": {"x": 1}})
            w.close()
            lines = Path(path).read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "url,error,verdict,nested")
        self.assertEqual(lines[2], 'b,,PASS,"{""x"": 1}"')


# --------------------------------------------------------------------------- CLI against a mock API

class DryRunTest(unittest.TestCase):
    def test_every_subcommand(self):
        cases = [
            ["sites"],
            ["freshness", SITE],
            ["freshness", SITE, "--scope", "generativeAi"],
            ["query", SITE, "--start", "2026-11-01", "--end", "2026-11-02", "--dimensions",
             "page,query", "--daily"],
            ["query", SITE, "--start", "3d", "--end", "yesterday", "--filter", "page:contains:/b/",
             "--filter-list", "country:usa,can"],
            ["inspect", SITE, "https://example.com/a"],
            ["sitemaps", SITE],
            ["sitemap-submit", SITE, "https://example.com/sitemap.xml"],
            ["sitemap-delete", SITE, "https://example.com/sitemap.xml"],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                code, _, _ = run(None, *argv, "--dry-run")
                self.assertEqual(code, 0)

    def test_scope_is_sent(self):
        code, _, err = run(None, "query", SITE, "--start", "2026-11-01", "--end", "2026-11-01",
                           "--scope", "generativeAi", "--type", "web,discover", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn('"scope": "generativeAi"', err)

    def test_scope_rejects_unsupported_type(self):
        code, _, err = run(None, "query", SITE, "--start", "2026-11-01", "--end", "2026-11-01",
                           "--scope", "generativeAi", "--type", "image", "--dry-run")
        self.assertEqual(code, gsc.EXIT_USAGE)
        self.assertIn("generativeAi", err)

    def test_scope_warns_before_first_day(self):
        code, _, err = run(None, "query", SITE, "--start", "2026-05-01", "--end", "2026-05-01",
                           "--scope", "generativeAi", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("2026-05-18", err)

    def test_writes_need_yes(self):
        code, _, err = run(None, "sitemap-submit", SITE, "https://example.com/s.xml",
                           "--token", "t")
        self.assertEqual(code, gsc.EXIT_USAGE)
        self.assertIn("--yes", err)


class QueryTest(unittest.TestCase):
    def test_paging_past_25k(self):
        def handler(method, path, body, headers):
            start = body["startRow"]
            n = {0: 25000, 25000: 25000, 50000: 1234}[start]
            return 200, {"rows": rows(n, start)}

        with MockApi(handler) as api:
            code, out, _ = run(api, "query", SITE, "--start", "2026-11-14", "--end", "2026-11-14",
                               "--dimensions", "query", "--token", "t")
        self.assertEqual(code, 0)
        self.assertEqual([r["body"]["startRow"] for r in api.requests], [0, 25000, 50000])
        self.assertTrue(all(r["body"]["rowLimit"] == 25000 for r in api.requests))
        self.assertEqual(len(jsonl(out)), 51234)
        path = api.requests[0]["path"]
        self.assertEqual(path, "/webmasters/v3/sites/sc-domain%3Aexample.com/searchAnalytics/query")

    def test_row_limit_and_empty_rows(self):
        with MockApi(lambda *a: (200, {})) as api:   # no "rows" key at all
            code, out, _ = run(api, "query", SITE, "--start", "2026-11-14", "--end", "2026-11-14",
                               "--row-limit", "10", "--token", "t")
        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        self.assertEqual(api.requests[0]["body"]["rowLimit"], 10)

    def test_rate_limit_retry(self):
        calls = []

        def handler(method, path, body, headers):
            calls.append(1)
            if len(calls) == 1:
                return 429, error(429, "Too many requests", "rateLimitExceeded")
            if len(calls) == 2:
                return 403, error(403, "User rate limit exceeded", "userRateLimitExceeded")
            return 200, {"rows": rows(2)}

        with MockApi(handler) as api:
            code, out, err = run(api, "query", SITE, "--start", "2026-11-14", "--end", "2026-11-14",
                                 "--dimensions", "query", "--token", "t")
        self.assertEqual(code, 0)
        self.assertEqual(len(api.requests), 3)
        self.assertEqual(len(jsonl(out)), 2)
        self.assertIn("retry 2/", err)

    def test_quota_exceeded_stops_with_exit_3_and_keeps_rows(self):
        def handler(method, path, body, headers):
            if body["startDate"] == "2026-11-01":
                return 200, {"rows": rows(3)}
            return 403, error(403, "Search Analytics load quota exceeded", "quotaExceeded")

        with MockApi(handler) as api:
            code, out, err = run(api, "query", SITE, "--start", "2026-11-01", "--end", "2026-11-03",
                                 "--daily", "--dimensions", "query", "--token", "t")
        self.assertEqual(code, gsc.EXIT_QUOTA)
        self.assertEqual(len(api.requests), 2)       # no retries, no third day
        out_rows = jsonl(out)
        self.assertEqual(len(out_rows), 3)
        self.assertEqual(out_rows[0]["date"], "2026-11-01")
        self.assertIn("STOPPED", err)

    def test_gzip_response(self):
        def handler(method, path, body, headers):
            assert "gzip" in headers.get("Accept-Encoding", "")
            assert "gzip" in headers.get("User-Agent", "")
            return 200, {"rows": rows(5)}, {"gzip": True}

        with MockApi(handler) as api:
            code, out, _ = run(api, "query", SITE, "--start", "2026-11-14", "--end", "2026-11-14",
                               "--dimensions", "query", "--token", "t")
        self.assertEqual(code, 0)
        self.assertEqual(len(jsonl(out)), 5)

    def test_scope_in_request(self):
        with MockApi(lambda *a: (200, {"rows": rows(1)})) as api:
            code, _, _ = run(api, "query", SITE, "--start", "2026-11-14", "--end", "2026-11-14",
                             "--scope", "generativeAi", "--token", "t")
        self.assertEqual(code, 0)
        self.assertEqual(api.requests[0]["body"]["scope"], "generativeAi")


class InspectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = os.path.join(self.tmp.name, "ledger.json")

    def tearDown(self):
        self.tmp.cleanup()

    def _ok(self, method, path, body, headers):
        if "bad" in body["inspectionUrl"]:
            return 400, error(400, "URL not in property", status="INVALID_ARGUMENT")
        return 200, {"inspectionResult": {
            "indexStatusResult": {"verdict": "PASS", "googleCanonical": "https://example.com/x",
                                  "userCanonical": "https://example.com/y"},
            "inspectionResultLink": "https://search.google.com/x"}}

    def test_ledger_budget(self):
        urls = ["https://example.com/1", "https://example.com/2", "https://example.com/3"]
        with MockApi(self._ok) as api:
            code, out, _ = run(api, "inspect", SITE, *urls, "--budget", "2", "--qps", "10",
                               "--ledger", self.ledger, "--token", "t")
            self.assertEqual(code, 0)
            self.assertEqual(len(api.requests), 2)
            got = jsonl(out)
            self.assertTrue(got[0]["canonicalMismatch"])
            ledger = json.loads(Path(self.ledger).read_text())
            self.assertEqual(list(ledger[SITE].values()), [2])
            # second run the same day: budget used up, nothing sent
            code, out, _ = run(api, "inspect", SITE, *urls, "--budget", "2", "--qps", "10",
                               "--ledger", self.ledger, "--token", "t")
            self.assertEqual(code, 0)
            self.assertEqual(len(api.requests), 2)

    def test_400_is_recorded_and_counted(self):
        with MockApi(self._ok) as api:
            code, out, _ = run(api, "inspect", SITE, "https://example.com/bad", "https://example.com/ok",
                               "--qps", "10", "--ledger", self.ledger, "--token", "t")
        self.assertEqual(code, 0)
        got = jsonl(out)
        self.assertIn("error", got[0])
        self.assertEqual(got[1]["verdict"], "PASS")
        self.assertEqual(list(json.loads(Path(self.ledger).read_text())[SITE].values()), [2])

    def test_full_csv_keeps_columns_after_an_error_row(self):
        with MockApi(self._ok) as api:
            code, out, _ = run(api, "inspect", SITE, "https://example.com/bad",
                               "https://example.com/ok", "--full", "--format", "csv", "--qps", "10",
                               "--ledger", self.ledger, "--token", "t")
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(lines[0], "url,error,indexStatusResult,inspectionResultLink")
        self.assertIn("PASS", lines[2])

    def test_daily_quota_stops_with_exit_3(self):
        def handler(method, path, body, headers):
            return 429, error(429, "Quota exceeded for quota metric 'Inspection requests' and "
                                   "limit 'per day per site'", status="RESOURCE_EXHAUSTED")

        with MockApi(handler) as api:
            code, _, err = run(api, "inspect", SITE, "https://example.com/1", "https://example.com/2",
                               "--qps", "10", "--ledger", self.ledger, "--token", "t")
        self.assertEqual(code, gsc.EXIT_QUOTA)
        self.assertEqual(len(api.requests), 1)        # stopped at once, no backoff retries
        self.assertIn("STOPPED", err)
        ledger = json.loads(Path(self.ledger).read_text())
        self.assertEqual(list(ledger[SITE].values()), [gsc.INSPECT_DAILY_LIMIT])


class OtherCommandsTest(unittest.TestCase):
    def test_sites_includes_platform_properties(self):
        payload = {"siteEntry": [
            {"siteUrl": "sc-domain:example.com", "permissionLevel": "siteOwner"},
            {"siteUrl": "sc-creator-profile:tiktok.com/user/xyz", "permissionLevel": "siteFullUser",
             "platformProperty": {"platform": "tiktok", "handle": "xyz"}},
        ]}
        with MockApi(lambda *a: (200, payload)) as api:
            code, out, _ = run(api, "sites", "--token", "t")
        self.assertEqual(code, 0)
        got = {r["siteUrl"]: r for r in jsonl(out)}
        self.assertEqual(got["sc-creator-profile:tiktok.com/user/xyz"]["platform"], "tiktok")
        self.assertEqual(got["sc-creator-profile:tiktok.com/user/xyz"]["handle"], "xyz")
        self.assertIsNone(got["sc-domain:example.com"]["platform"])

    def test_freshness_honours_out(self):
        def handler(method, path, body, headers):
            if body["dataState"] == "final":
                return 200, {"rows": [{"keys": ["2026-12-06"]}, {"keys": ["2026-12-07"]}]}
            return 200, {"rows": [{"keys": ["2026-12-09"]}],
                         "metadata": {"firstIncompleteDate": "2026-12-08"}}

        with tempfile.TemporaryDirectory() as tmp, MockApi(handler) as api:
            out_path = os.path.join(tmp, "fresh.json")
            code, out, _ = run(api, "freshness", SITE, "--out", out_path, "--token", "t")
            result = json.loads(Path(out_path).read_text())
        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        self.assertEqual(result["lastFinalDate"], "2026-12-07")
        self.assertEqual(result["lastFreshDate"], "2026-12-09")
        self.assertEqual(result["firstIncompleteDate"], "2026-12-08")

    def test_sitemaps_casts_counts(self):
        payload = {"sitemap": [{"path": "https://example.com/s.xml", "errors": "1", "warnings": "0",
                                "contents": [{"type": "web", "submitted": "10", "indexed": "0"}]}]}
        with MockApi(lambda *a: (200, payload)) as api:
            code, out, _ = run(api, "sitemaps", SITE, "--token", "t")
        self.assertEqual(code, 0)
        row = jsonl(out)[0]
        self.assertEqual((row["errors"], row["submittedUrls"]), (1, 10))
        self.assertNotIn("indexed", row["contents"][0])


class ClientTest(unittest.TestCase):
    def test_refreshes_token_once_on_401(self):
        def handler(method, path, body, headers):
            if headers.get("Authorization") == "Bearer new":
                return 200, {"ok": True}
            return 401, error(401, "Request had invalid authentication credentials", "authError")

        with MockApi(handler) as api, mock.patch.object(gsc, "API_ROOT", api.root), \
                contextlib.redirect_stderr(io.StringIO()):
            client = gsc.Client("old", 0, 0, False, False, refresh=lambda: "new")
            self.assertEqual(client.request("GET", "/webmasters/v3/sites"), {"ok": True})
            self.assertEqual(client.token, "new")
            fixed = gsc.Client("old", 0, 0, False, False)
            with self.assertRaises(gsc.ApiError) as cm:
                fixed.request("GET", "/webmasters/v3/sites")
            self.assertEqual(cm.exception.status, 401)

    def test_read_timeout_is_retried(self):
        calls = []

        def handler(method, path, body, headers):
            calls.append(1)
            if len(calls) == 1:
                threading.Event().wait(1.0)   # not time.sleep: the test patches it out
            return 200, {"ok": True}

        with MockApi(handler) as api, mock.patch.object(gsc, "API_ROOT", api.root), \
                mock.patch.object(gsc.time, "sleep"), contextlib.redirect_stderr(io.StringIO()):
            client = gsc.Client("t", 0, 2, False, False)
            client.timeout = 0.3
            self.assertEqual(client.request("GET", "/webmasters/v3/sites"), {"ok": True})
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
