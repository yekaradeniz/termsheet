"""What termsheet reads, writes and sends, against a fake Google."""
import datetime
import json
import os
import stat
import threading
import unittest
import urllib.parse
import urllib.request

import helpers
from helpers import FakeGoogle, TermsheetTest, term

import termsheet


class Config(TermsheetTest):
    def test_ids_are_normalised_and_defaults_filled(self):
        config = self.config()
        report = config["reports"][0]
        self.assertEqual(report["accounts"], [{"id": "1234567890", "name": None}])
        self.assertEqual((report["language"], report["top_n"]), ("en", 250))
        self.assertFalse(config["link_sharing"])

    def test_every_problem_is_listed_at_once(self):
        with self.assertRaises(termsheet.TermsheetError) as caught:
            termsheet.validate({"reports": [{
                "accounts": [{"id": "12-34"}], "recipients": ["not-an-address"],
                "language": "de", "top_n": 0}]})
        text = str(caught.exception)
        self.assertIn("4 problem(s)", text)
        for part in ("10 digits", "not an email address", "language must be", "top_n must be"):
            self.assertIn(part, text)

    def test_one_account_in_two_reports_is_refused(self):
        with self.assertRaises(termsheet.TermsheetError) as caught:
            termsheet.validate({"reports": [
                {"accounts": [{"id": "1234567890"}], "recipients": ["a@example.com"]},
                {"accounts": [{"id": "123-456-7890"}], "recipients": ["b@example.com"]}]})
        self.assertIn("listed twice", str(caught.exception))

    def test_link_sharing_needs_a_real_true(self):
        self.assertFalse(self.config(link_sharing="yes")["link_sharing"])
        self.assertTrue(self.config(link_sharing=True)["link_sharing"])

    def test_the_example_config_is_valid(self):
        termsheet.load_config(os.path.join(helpers.REPO, "config.example.json"))

    def test_a_missing_config_says_what_to_do(self):
        with self.assertRaises(termsheet.TermsheetError) as caught:
            termsheet.load_config(os.path.join(self.tmp, "config.json"))
        self.assertIn("config.example.json", str(caught.exception))


class DatesAndText(unittest.TestCase):
    def test_previous_month_crosses_the_year(self):
        self.assertEqual(termsheet.previous_month(datetime.date(2027, 1, 1)), (2026, 12))
        self.assertEqual(termsheet.previous_month(datetime.date(2026, 3, 31)), (2026, 2))

    def test_month_label_in_both_languages(self):
        self.assertEqual(termsheet.month_label(2026, 11, "en"), "November 2026")
        self.assertEqual(termsheet.month_label(2026, 11, "tr"), "Kasım 2026")

    def test_mail_escapes_an_account_name(self):
        body = termsheet.mail_html("en", "November 2026",
                                   [("<b>Shop</b> & Co", "https://docs.google.com/x")], 250, "Sam")
        self.assertIn("&lt;b&gt;Shop&lt;/b&gt; &amp; Co", body)
        self.assertNotIn("<b>Shop", body)
        self.assertIn("Best regards,<br>Sam", body)

    def test_no_sender_name_leaves_no_empty_signature(self):
        self.assertNotIn("<br>", termsheet.mail_html("tr", "Kasım 2026", [("A", "u")], 250, ""))


class Rows(unittest.TestCase):
    def test_strings_become_numbers_and_micros_become_money(self):
        rows = termsheet.parse_rows([term("red shoes", 12345678, clicks=7)], "searchTermView")
        self.assertEqual(rows, [["red shoes", "Brand", 7, 12.35, 0.25, 40, 1.5]])

    def test_a_row_with_no_metrics_is_all_zero(self):
        rows = termsheet.parse_rows([{"searchTermView": {"searchTerm": "x"}}], "searchTermView")
        self.assertEqual(rows, [["x", "", 0, 0.0, 0.0, 0, 0.0]])

    def test_search_and_pmax_are_merged_by_cost_and_cut(self):
        search = termsheet.parse_rows([term("a", 5000000), term("b", 1000000)], "searchTermView")
        pmax = termsheet.parse_rows([term("c", 3000000, "campaignSearchTermView")],
                                    "campaignSearchTermView")
        self.assertEqual([row[0] for row in termsheet.top_terms(search, pmax, 2)], ["a", "c"])

    def test_the_limit_reaches_the_query_as_a_number_only(self):
        with self.assertRaises(ValueError):
            termsheet.queries("5; DROP")
        search, pmax = termsheet.queries(50)
        self.assertTrue(search.endswith("LIMIT 50") and pmax.endswith("LIMIT 50"))


class Run(TermsheetTest):
    def test_a_full_run_creates_shares_and_mails_once(self):
        fake = FakeGoogle(pmax=[term("blue shoes", 20000000, "campaignSearchTermView")])
        self.assertEqual(self.run_it(fake), 1)
        self.assertEqual(len(fake.made("sheet")), 1)
        self.assertEqual(fake.made("sheet")[0]["body"],
                         {"properties": {"title": "Example Store - November 2026 - Search terms"}})
        values = [c["body"]["values"] for c in fake.calls if "/values/A1" in c["url"]][0]
        self.assertEqual(values[0][3], "Cost (USD)")
        self.assertEqual([row[0] for row in values[1:]], ["blue shoes", "red shoes"])
        self.assertEqual([c["body"]["emailAddress"] for c in fake.made("share")],
                         ["client@example.com"])
        self.assertEqual(len(fake.made("mail")), 1)

    def test_a_dry_run_reads_and_changes_nothing(self):
        fake = FakeGoogle()
        self.assertEqual(self.run_it(fake, dry_run=True), 0)
        self.assertEqual(len(fake.queries()), 3)
        self.assertEqual(fake.made("sheet") + fake.made("share") + fake.made("mail"), [])
        self.assertFalse(os.path.exists(self.state))
        self.assertIn("Example Store: 1 rows", self.lines)

    def test_a_second_run_in_the_same_month_mails_nobody(self):
        self.run_it(FakeGoogle())
        again = FakeGoogle()
        self.assertEqual(self.run_it(again, today=datetime.date(2026, 12, 9)), 0)
        self.assertEqual(again.calls, [])

    def test_the_next_month_mails_again(self):
        self.run_it(FakeGoogle())
        self.assertEqual(self.run_it(FakeGoogle(), today=datetime.date(2027, 1, 1)), 1)

    def test_a_failed_second_report_does_not_resend_the_first(self):
        config = termsheet.validate({"reports": [
            {"accounts": [{"id": "1111111111"}], "recipients": ["a@example.com"]},
            {"accounts": [{"id": "2222222222"}], "recipients": ["b@example.com"]}]})
        broken = FakeGoogle(fail={"customers/2222222222": (403, {"error": {"message": "denied"}})})
        with self.assertRaises(termsheet.TermsheetError):
            self.run_it(broken, config=config)
        self.assertEqual(len(broken.made("mail")), 1)
        fixed = FakeGoogle()
        self.assertEqual(self.run_it(fixed, config=config), 1)
        self.assertNotIn("customers/1111111111", " ".join(c["url"] for c in fixed.calls))

    def test_an_account_with_no_terms_gets_no_sheet_and_no_mail(self):
        fake = FakeGoogle(search=[])
        self.assertEqual(self.run_it(fake), 0)
        self.assertEqual(fake.made("sheet") + fake.made("mail"), [])

    def test_a_pmax_failure_still_sends_the_search_report(self):
        fake = FakeGoogle()
        real = fake.__call__

        def no_pmax(method, url, headers, data):
            if data and b"campaign_search_term_view" in data:
                fake.calls.append({"method": method, "url": url, "headers": headers, "body": None})
                return 400, b'{"error": {"message": "unsupported"}}'
            return real(method, url, headers, data)

        google = termsheet.Google(dict(helpers.CREDENTIALS), transport=no_pmax,
                                  sleep=lambda seconds: None)
        mails = termsheet.run(self.config(), google, datetime.date(2026, 12, 1), self.state,
                              log=self.lines.append)
        self.assertEqual(mails, 1)
        self.assertTrue(any("Performance Max terms skipped" in line for line in self.lines))

    def test_only_reruns_one_account_and_leaves_the_month_mark_alone(self):
        self.run_it(FakeGoogle())
        with open(self.state, encoding="utf-8") as handle:
            before = handle.read()
        self.assertEqual(self.run_it(FakeGoogle(), only="1234567890"), 1)
        with open(self.state, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), before)
        with self.assertRaises(termsheet.TermsheetError):
            self.run_it(FakeGoogle(), only="nobody")

    def test_link_sharing_is_off_unless_asked(self):
        fake = FakeGoogle()
        self.run_it(fake)
        self.assertEqual([c["body"]["type"] for c in fake.made("share")], ["user"])
        self.state = os.path.join(self.tmp, "other.json")
        open_fake = FakeGoogle()
        self.run_it(open_fake, config=self.config(link_sharing=True))
        self.assertEqual([c["body"]["type"] for c in open_fake.made("share")], ["anyone", "user"])

    def test_the_manager_id_and_the_legacy_token_travel_as_headers(self):
        fake = FakeGoogle()
        credentials = dict(helpers.CREDENTIALS, developer_token="legacy")
        google = termsheet.Google(credentials, transport=fake, sleep=lambda seconds: None)
        google.ads("1234567890", "SELECT 1", "9999999999")
        headers = fake.calls[-1]["headers"]
        self.assertEqual(headers["login-customer-id"], "9999999999")
        self.assertEqual(headers["developer-token"], "legacy")
        self.run_it(fake)
        self.assertNotIn("developer-token", fake.calls[-1]["headers"])


class Http(TermsheetTest):
    def test_a_temporary_error_is_retried_then_succeeds(self):
        answers = [(503, b"{}"), (0, b"reset"), (200, b'{"ok": true}')]
        waits = []

        def transport(method, url, headers, data):
            if "token" in url:
                return 200, b'{"access_token": "a"}'
            return answers.pop(0)

        google = termsheet.Google(dict(helpers.CREDENTIALS), transport=transport,
                                  sleep=waits.append)
        self.assertEqual(google.call("GET", "https://example.com/x"), {"ok": True})
        self.assertEqual(waits, [1, 2])

    def test_a_permanent_error_is_raised_with_googles_reason_and_no_token(self):
        fake = FakeGoogle(fail={"googleAds": (403, {"error": {
            "message": "The caller does not have permission",
            "details": [{"errors": [{"errorCode": {"authorizationError": "USER_PERMISSION_DENIED"}}]}]}})})
        with self.assertRaises(termsheet.TermsheetError) as caught:
            self.google(fake).ads("1234567890", "SELECT 1")
        text = str(caught.exception)
        self.assertIn("USER_PERMISSION_DENIED", text)
        self.assertNotIn("access", text.replace("permission", ""))

    def test_a_refused_refresh_token_says_to_run_auth(self):
        fake = FakeGoogle(fail={"oauth2": (400, {"error": "invalid_grant",
                                                  "error_description": "Token has been expired"})})
        with self.assertRaises(termsheet.TermsheetError) as caught:
            self.google(fake).token()
        self.assertIn("termsheet.py auth", str(caught.exception))


class Credentials(TermsheetTest):
    def test_the_environment_wins_over_the_token_file(self):
        path = os.path.join(self.tmp, "token.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"client_id": "file", "client_secret": "file", "refresh_token": "file"}, handle)
        found = termsheet.load_credentials({"GOOGLE_REFRESH_TOKEN": "env"}, path)
        self.assertEqual((found["client_id"], found["refresh_token"]), ("file", "env"))

    def test_missing_credentials_name_what_is_missing(self):
        with self.assertRaises(termsheet.TermsheetError) as caught:
            termsheet.load_credentials({"GOOGLE_CLIENT_ID": "x"}, os.path.join(self.tmp, "none"))
        self.assertIn("missing client_secret, refresh_token", str(caught.exception))

    def test_auth_saves_the_token_for_the_owner_only_and_prints_no_secret(self):
        path = os.path.join(self.tmp, "token.json")
        exchanged = {}

        def transport(method, url, headers, data):
            exchanged.update(urllib.parse.parse_qsl(data.decode()))
            return 200, b'{"refresh_token": "the-refresh-token"}'

        def browser(url):
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
            exchanged["asked"] = query
            back = "{}/?state={}&code=the-code".format(query["redirect_uri"], query["state"])
            threading.Thread(target=lambda: urllib.request.urlopen(back).read()).start()

        termsheet.auth("id", "the-client-secret", path, transport=transport, open_browser=browser,
                       log=self.lines.append, wait_seconds=10)
        self.assertEqual(exchanged["code"], "the-code")
        self.assertEqual(exchanged["asked"]["code_challenge_method"], "S256")
        self.assertEqual(exchanged["asked"]["scope"].split(), list(termsheet.SCOPES))
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        printed = "\n".join(self.lines)
        self.assertNotIn("the-refresh-token", printed)
        self.assertNotIn("the-client-secret", printed)

    def test_auth_ignores_a_callback_with_the_wrong_state(self):
        def browser(url):
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
            back = "{}/?state=forged&code=stolen".format(query["redirect_uri"])
            threading.Thread(target=lambda: urllib.request.urlopen(back).read()).start()

        with self.assertRaises(termsheet.TermsheetError):
            termsheet.auth("id", "secret", os.path.join(self.tmp, "token.json"),
                           transport=lambda *a: (200, b"{}"), open_browser=browser,
                           log=self.lines.append, wait_seconds=2)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "token.json")))


if __name__ == "__main__":
    unittest.main()
