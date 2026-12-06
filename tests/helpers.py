"""The one place tests get a temp folder and a fake Google.

Every test file imports this module, so the cleanup below holds however the
tests are started: the full run, one file, one test. tests/test_hygiene.py
fails if a test file skips this module or opens a temp folder on its own.

Cleanup has three layers:
  1. Each test's folder is removed when the test ends (addCleanup).
  2. The process's root folder is removed at exit (atexit).
  3. On import, roots older than one hour are removed. A run killed by a signal
     skips 1 and 2, so the next run picks up what it left. Own prefix only,
     folders only.
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import termsheet  # noqa: E402

PREFIX = "termsheet-test-"
STALE_SECONDS = 3600
_root = None


def sweep_stale(now=None, folder=None):
    """Remove this suite's own roots older than STALE_SECONDS. Returns how many."""
    folder = folder or tempfile.gettempdir()
    now = now or time.time()
    removed = 0
    try:
        names = os.listdir(folder)
    except OSError:
        return 0
    for name in names:
        path = os.path.join(folder, name)
        try:
            if name.startswith(PREFIX) and os.path.isdir(path) and not os.path.islink(path) \
                    and now - os.path.getmtime(path) > STALE_SECONDS:
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
        except OSError:
            pass
    return removed


def root():
    """This process's single temp root, created on first use."""
    global _root
    if _root is None:
        _root = tempfile.mkdtemp(prefix=PREFIX)
        atexit.register(shutil.rmtree, _root, True)
    return _root


sweep_stale()

CREDENTIALS = {"client_id": "id", "client_secret": "secret", "refresh_token": "refresh",
               "developer_token": None}


def term(text, cost_micros, view="searchTermView", campaign="Brand", clicks=3):
    """One API row, in the shape Google sends: whole numbers as strings."""
    return {view: {"searchTerm": text}, "campaign": {"name": campaign},
            "metrics": {"clicks": str(clicks), "costMicros": str(cost_micros),
                        "averageCpc": 250000.0, "impressions": "40", "conversions": 1.5}}


class FakeGoogle:
    """A transport that answers like Google and records every call it gets."""

    def __init__(self, search=None, pmax=None, fail=None):
        self.search = [term("red shoes", 9000000)] if search is None else search
        self.pmax = [] if pmax is None else pmax
        self.fail = fail or {}  # part of a url -> (status, body dict)
        self.calls = []

    def __call__(self, method, url, headers, data):
        body = None
        if data and headers.get("Content-Type") == "application/json":
            body = json.loads(data)
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": body})
        for part, (status, answer) in self.fail.items():
            if part in url:
                return status, json.dumps(answer).encode()
        if "oauth2.googleapis.com/token" in url:
            return 200, b'{"access_token": "access"}'
        if "googleAds:search" in url:
            query = body["query"]
            if "FROM customer " in query:
                return 200, json.dumps({"results": [{"customer": {
                    "descriptiveName": "Example Store", "currencyCode": "USD"}}]}).encode()
            rows = self.pmax if "campaign_search_term_view" in query else self.search
            return 200, json.dumps({"results": rows} if rows else {}).encode()
        if url == termsheet.SHEETS_URL:
            return 200, json.dumps({"spreadsheetId": "sheet{}".format(len(self.made("sheet")) ),
                                    "sheets": [{"properties": {"sheetId": 0}}]}).encode()
        if "gmail.googleapis.com" in url:
            return 200, b'{"id": "mail1"}'
        return 200, b"{}"

    def made(self, what):
        """Calls that created something: 'sheet', 'share' or 'mail'."""
        match = {"sheet": lambda c: c["url"] == termsheet.SHEETS_URL,
                 "share": lambda c: "/permissions" in c["url"],
                 "mail": lambda c: "gmail.googleapis.com" in c["url"]}[what]
        return [call for call in self.calls if match(call)]

    def queries(self):
        return [c["body"]["query"] for c in self.calls if "googleAds:search" in c["url"]]


class TermsheetTest(unittest.TestCase):
    """A test with its own folder for the state file and the token file."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir=root())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, "state.json")
        self.lines = []

    def config(self, **changes):
        report = {"accounts": [{"id": "123-456-7890"}], "recipients": ["client@example.com"]}
        report.update(changes.pop("report", {}))
        raw = {"sender_name": "Sam", "reports": [report]}
        raw.update(changes)
        return termsheet.validate(raw)

    def google(self, fake):
        return termsheet.Google(dict(CREDENTIALS), transport=fake, sleep=lambda seconds: None)

    def run_it(self, fake, config=None, today=None, **options):
        import datetime
        return termsheet.run(config or self.config(), self.google(fake),
                             today or datetime.date(2026, 12, 1), self.state,
                             log=self.lines.append, **options)
