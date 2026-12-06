"""Two promises the README makes, kept by tests.

1. termsheet only reads from Google Ads.
2. The repository holds nobody's real address or account id.
"""
import os
import re
import subprocess
import unittest

import helpers
from helpers import FakeGoogle, TermsheetTest

import termsheet

# Every way the Google Ads API changes an account ends in one of these.
WRITES = re.compile(r":mutate|Operation\b|uploadClickConversions|uploadUserData|:generate|"
                    r"\b(UPDATE|REMOVE|CREATE)\b")
ADDRESS = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ALLOWED_ADDRESS = re.compile(r"@(example\.com|users\.noreply\.github\.com)$")
ACCOUNT_ID = re.compile(r"\b\d{3}-\d{3}-\d{4}\b|\b\d{10}\b")
PLACEHOLDER_IDS = {"123-456-7890", "1234567890", "1111111111", "2222222222", "9999999999",
                   "987-654-3210"}


def write_calls(source):
    return sorted(set(match.group(0) for match in WRITES.finditer(source)))


def tracked_files():
    listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                            cwd=helpers.REPO, capture_output=True, text=True, check=True)
    return [name for name in listed.stdout.splitlines() if name]


def private_data(name, text):
    found = [a for a in ADDRESS.findall(text) if not ALLOWED_ADDRESS.search(a)]
    found += [i for i in ACCOUNT_ID.findall(text) if i not in PLACEHOLDER_IDS]
    return ["{}: {}".format(name, item) for item in found]


class ReadOnly(TermsheetTest):
    def test_the_source_holds_no_write_call_to_google_ads(self):
        with open(os.path.join(helpers.REPO, "termsheet.py"), encoding="utf-8") as handle:
            self.assertEqual(write_calls(handle.read()), [])

    def test_the_check_goes_red_on_a_write_call(self):
        self.assertEqual(write_calls('url = base + "/campaigns:mutate"'), [":mutate"])
        self.assertEqual(write_calls("CampaignOperation(update=x)"), ["Operation"])

    def test_every_ads_request_is_a_search_with_a_select(self):
        fake = FakeGoogle()
        self.run_it(fake)
        ads = [call for call in fake.calls if "googleads.googleapis.com" in call["url"]]
        self.assertEqual(len(ads), 3)
        for call in ads:
            self.assertTrue(call["url"].endswith("/googleAds:search"), call["url"])
            self.assertTrue(call["body"]["query"].startswith("SELECT "))

    def test_the_scopes_cannot_read_mail_or_other_drive_files(self):
        self.assertEqual([scope.rsplit("/", 1)[-1] for scope in termsheet.SCOPES],
                         ["adwords", "drive.file", "gmail.send"])


class NoPrivateData(unittest.TestCase):
    def test_no_file_holds_a_real_address_or_account_id(self):
        problems = []
        for name in tracked_files():
            if name == "tests/test_readonly.py":
                continue  # this file names the placeholder ids in order to allow them
            with open(os.path.join(helpers.REPO, name), encoding="utf-8") as handle:
                problems += private_data(name, handle.read())
        self.assertEqual(problems, [])

    def test_the_check_goes_red_on_a_real_looking_address_or_id(self):
        self.assertEqual(len(private_data("x", "mail jane@client-shop.com about 555-123-4567")), 2)
        self.assertEqual(private_data("x", "client@example.com 123-456-7890"), [])

    def test_the_token_file_the_config_and_the_state_are_ignored_by_git(self):
        with open(os.path.join(helpers.REPO, ".gitignore"), encoding="utf-8") as handle:
            ignored = handle.read().split()
        for name in (termsheet.TOKEN_FILE, "config.json"):
            self.assertIn(name, ignored)


if __name__ == "__main__":
    unittest.main()
