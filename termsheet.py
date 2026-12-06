#!/usr/bin/env python3
"""termsheet: last month's Google Ads search terms, in a Google Sheet, by email.

Once a month it reads the top search terms by cost for each account (Search,
Shopping and Performance Max together), writes them to a new Google Sheet,
gives the recipients edit access and mails them the link. The recipient marks
the unwanted terms in red and you exclude them.

It only reads from Google Ads. No call in this file changes a campaign, a
budget, a keyword or a negative list. tests/test_readonly.py keeps it that way.

Python 3.8+, standard library only.

    python3 termsheet.py auth                 one time: get a refresh token
    python3 termsheet.py run --dry-run        read everything, create nothing
    python3 termsheet.py run                  create sheets, share, mail
    python3 termsheet.py run --only "Store"   one account, ignores the month mark
"""
import argparse
import base64
import calendar
import datetime
import email.mime.multipart
import email.mime.text
import hashlib
import html
import http.server
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

API_VERSION = "v26"
ADS_URL = "https://googleads.googleapis.com"
SHEETS_URL = "https://sheets.googleapis.com/v4/spreadsheets"
DRIVE_URL = "https://www.googleapis.com/drive/v3/files"
GMAIL_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
TOKEN_URL = "https://oauth2.googleapis.com/token"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"

# adwords: read the search terms. drive.file: create and share only the sheets
# this tool creates, it cannot see any other file. gmail.send: send, not read.
SCOPES = (
    "https://www.googleapis.com/auth/adwords",
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/gmail.send",
)

DEFAULT_TOP_N = 250
MAX_TOP_N = 10000  # one page of the search endpoint
TRANSIENT = (429, 500, 502, 503, 504)
TOKEN_FILE = "termsheet_token.json"
STATE_FILE = "termsheet_state.json"

HEADERS = {
    "en": ["Search term", "Campaign", "Clicks", "Cost ({cur})", "Avg. CPC ({cur})",
           "Impressions", "Conversions"],
    "tr": ["Arama terimi", "Kampanya", "Tıklama", "Maliyet ({cur})", "Ort. TBM ({cur})",
           "Gösterim", "Dönüşüm"],
}
MONTHS_TR = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos",
             "Eylül", "Ekim", "Kasım", "Aralık"]
TEXT = {
    "en": {
        "subject": "{month} - {names} | Top {n} search term report",
        "hello": "Hello,",
        "intro": "The top {n} search terms for {month} are ready:",
        "note": "If a term is not one you want to pay for, mark its row in red and "
                "reply to this mail. It will be excluded from the account.",
        "bye": "Best regards,",
    },
    "tr": {
        "subject": "{month} - {names} | Top {n} arama terimi raporu",
        "hello": "Merhaba,",
        "intro": "{month} dönemine ait ilk {n} arama terimi hazır:",
        "note": "İstemediğiniz bir arama terimi varsa satırını kırmızı ile işaretleyip "
                "bu maile dönüş yapabilirsiniz. Hesaptan hariç tutulur.",
        "bye": "İyi çalışmalar,",
    },
}

EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")


class TermsheetError(Exception):
    """A problem the user can act on. The message says what to do."""


# --- config -----------------------------------------------------------------

def clean_id(value, what="account id"):
    """'123-456-7890' or 1234567890 -> '1234567890'. Anything else is refused."""
    digits = re.sub(r"[\s-]", "", str(value))
    if not re.fullmatch(r"\d{10}", digits):
        raise TermsheetError("{} must be 10 digits, like 123-456-7890. Got: {!r}".format(what, value))
    return digits


def validate(config):
    """Return the config in its normal form, or raise with every problem listed."""
    problems = []
    if not isinstance(config, dict):
        raise TermsheetError("the config file must hold one JSON object")

    def top_n(value, where):
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_TOP_N:
            problems.append("{}: top_n must be a whole number from 1 to {}".format(where, MAX_TOP_N))
            return DEFAULT_TOP_N
        return value

    def manager(value, where):
        if value in (None, ""):
            return None
        try:
            return clean_id(value, "login_customer_id")
        except TermsheetError as err:
            problems.append("{}: {}".format(where, err))
            return None

    default_n = top_n(config.get("top_n", DEFAULT_TOP_N), "config")
    default_manager = manager(config.get("login_customer_id"), "config")
    reports = config.get("reports")
    if not isinstance(reports, list) or not reports:
        raise TermsheetError("the config needs a non-empty \"reports\" list")

    out, seen = [], set()
    for number, report in enumerate(reports, 1):
        where = "report {}".format(number)
        if not isinstance(report, dict):
            problems.append("{}: must be an object".format(where))
            continue
        accounts = []
        raw_accounts = report.get("accounts")
        if not isinstance(raw_accounts, list) or not raw_accounts:
            problems.append("{}: needs a non-empty \"accounts\" list".format(where))
            raw_accounts = []
        for account in raw_accounts:
            if not isinstance(account, dict):
                account = {"id": account}
            try:
                account_id = clean_id(account.get("id"))
            except TermsheetError as err:
                problems.append("{}: {}".format(where, err))
                continue
            if account_id in seen:
                problems.append("{}: account {} is listed twice".format(where, account_id))
            seen.add(account_id)
            name = account.get("name")
            accounts.append({"id": account_id, "name": str(name).strip() if name else None})
        recipients = report.get("recipients")
        if not isinstance(recipients, list) or not recipients:
            problems.append("{}: needs a non-empty \"recipients\" list".format(where))
            recipients = []
        for address in recipients:
            if not isinstance(address, str) or not EMAIL.match(address):
                problems.append("{}: {!r} is not an email address".format(where, address))
        language = report.get("language", "en")
        if language not in TEXT:
            problems.append("{}: language must be one of {}".format(where, sorted(TEXT)))
            language = "en"
        out.append({
            "accounts": accounts,
            "recipients": list(recipients),
            "language": language,
            "top_n": top_n(report.get("top_n", default_n), where),
            "login_customer_id": manager(report.get("login_customer_id"), where) or default_manager,
        })
    if problems:
        raise TermsheetError("the config has {} problem(s):\n  - {}".format(
            len(problems), "\n  - ".join(problems)))
    return {
        "sender_name": str(config.get("sender_name") or "").strip(),
        "link_sharing": config.get("link_sharing") is True,
        "api_version": str(config.get("api_version") or API_VERSION),
        "reports": out,
    }


def load_config(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return validate(json.load(handle))
    except FileNotFoundError:
        raise TermsheetError("no config file at {}. Copy config.example.json to config.json "
                             "and fill it in.".format(path))
    except ValueError as err:
        raise TermsheetError("{} is not valid JSON: {}".format(path, err))


# --- dates and text ---------------------------------------------------------

def previous_month(today):
    """(year, month) of the month before `today`."""
    last = today.replace(day=1) - datetime.timedelta(days=1)
    return last.year, last.month


def month_label(year, month, language):
    if language == "tr":
        return "{} {}".format(MONTHS_TR[month - 1], year)
    return "{} {}".format(calendar.month_name[month], year)


def sheet_title(name, label):
    return "{} - {} - Search terms".format(name, label)


def subject(language, label, names, top_n):
    return TEXT[language]["subject"].format(month=label, names=" & ".join(names), n=top_n)


def mail_html(language, label, links, top_n, sender_name):
    """links: [(account name, sheet url)]. Every value from outside is escaped."""
    text = TEXT[language]
    rows = "\n".join(
        '  <p>{name}: <a href="{url}">{url}</a></p>'.format(
            name=html.escape(name), url=html.escape(url, quote=True))
        for name, url in links)
    sign = "<br>{}".format(html.escape(sender_name)) if sender_name else ""
    return (
        '<div style="font-family: Arial, sans-serif; font-size: 14px; color: #333; '
        'line-height: 1.6;">\n'
        "  <p>{hello}</p>\n  <p>{intro}</p>\n{rows}\n  <p>{note}</p>\n  <p>{bye}{sign}</p>\n</div>\n"
    ).format(hello=text["hello"], intro=text["intro"].format(month=html.escape(label), n=top_n),
             rows=rows, note=text["note"], bye=text["bye"], sign=sign)


# --- search terms -----------------------------------------------------------

def queries(limit):
    """The two read-only GAQL queries. `limit` goes into the text, so it is an int."""
    limit = int(limit)
    fields = "campaign.name, metrics.clicks, metrics.cost_micros, metrics.average_cpc, " \
             "metrics.impressions, metrics.conversions"
    search = (
        "SELECT search_term_view.search_term, {fields} FROM search_term_view "
        "WHERE segments.date DURING LAST_MONTH AND search_term_view.status != 'EXCLUDED' "
        "ORDER BY metrics.cost_micros DESC LIMIT {limit}").format(fields=fields, limit=limit)
    # Performance Max terms are not in search_term_view. They come from this resource.
    pmax = (
        "SELECT campaign_search_term_view.search_term, {fields} FROM campaign_search_term_view "
        "WHERE segments.date DURING LAST_MONTH "
        "AND campaign.advertising_channel_type = 'PERFORMANCE_MAX' AND metrics.impressions > 0 "
        "ORDER BY metrics.cost_micros DESC LIMIT {limit}").format(fields=fields, limit=limit)
    return search, pmax


def parse_rows(results, view):
    """API rows -> sheet rows. The API sends whole numbers as strings and leaves out zeros."""
    rows = []
    for result in results or []:
        metrics = result.get("metrics") or {}
        rows.append([
            str((result.get(view) or {}).get("searchTerm", "")),
            str((result.get("campaign") or {}).get("name", "")),
            int(metrics.get("clicks", 0)),
            round(int(metrics.get("costMicros", 0)) / 1000000, 2),
            round(float(metrics.get("averageCpc", 0)) / 1000000, 2),
            int(metrics.get("impressions", 0)),
            round(float(metrics.get("conversions", 0)), 2),
        ])
    return rows


def top_terms(search_rows, pmax_rows, limit):
    """Both lists together, highest cost first, cut to `limit`."""
    return sorted(search_rows + pmax_rows, key=lambda row: row[3], reverse=True)[:limit]


# --- HTTP -------------------------------------------------------------------

def urllib_transport(method, url, headers, data):
    """(status, body bytes). Network failures come back as status 0."""
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()
    except (urllib.error.URLError, OSError) as err:
        return 0, str(getattr(err, "reason", err)).encode()


def error_text(body):
    """The shortest useful line from a Google error body. Never the request."""
    try:
        data = json.loads(body)
    except ValueError:
        return body.decode("utf-8", "replace")[:300]
    if isinstance(data, list) and data:
        data = data[0]
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict):
        codes = []
        for detail in error.get("details") or []:
            for item in detail.get("errors") or []:
                codes += list((item.get("errorCode") or {}).values())
        message = error.get("message", "")
        return "{} ({})".format(message, ", ".join(codes)) if codes else message
    if isinstance(data, dict) and data.get("error_description"):
        return "{}: {}".format(data.get("error"), data["error_description"])
    return str(data)[:300]


class Google:
    """One access token and the calls made with it."""

    def __init__(self, credentials, transport=urllib_transport, sleep=time.sleep,
                 api_version=API_VERSION):
        self.credentials = credentials
        self.transport = transport
        self.sleep = sleep
        self.api_version = api_version
        self._token = None

    def token(self):
        if self._token is None:
            data = urllib.parse.urlencode({
                "client_id": self.credentials["client_id"],
                "client_secret": self.credentials["client_secret"],
                "refresh_token": self.credentials["refresh_token"],
                "grant_type": "refresh_token",
            }).encode()
            status, body = self.transport(
                "POST", TOKEN_URL, {"Content-Type": "application/x-www-form-urlencoded"}, data)
            if status != 200:
                raise TermsheetError(
                    "Google refused the refresh token: {}. Run `python3 termsheet.py auth` "
                    "again.".format(error_text(body)))
            self._token = json.loads(body)["access_token"]
        return self._token

    def call(self, method, url, body=None, extra=None, retries=4):
        """JSON in, JSON out. Retries what Google marks as temporary, then raises."""
        headers = {"Authorization": "Bearer " + self.token(), "Content-Type": "application/json"}
        headers.update(extra or {})
        data = json.dumps(body).encode() if body is not None else None
        status, answer = 0, b""
        for attempt in range(retries + 1):
            status, answer = self.transport(method, url, headers, data)
            if 200 <= status < 300:
                return json.loads(answer) if answer.strip() else {}
            if (status == 0 or status in TRANSIENT) and attempt < retries:
                self.sleep(2 ** attempt)
                continue
            break
        raise TermsheetError("{} {}: HTTP {}: {}".format(
            method, url.split("?")[0], status or "no answer", error_text(answer)))

    def ads(self, customer_id, query, login_customer_id=None):
        extra = {}
        if login_customer_id:
            extra["login-customer-id"] = login_customer_id
        # Optional since Google moved access levels to the Cloud project. Sent only if set.
        if self.credentials.get("developer_token"):
            extra["developer-token"] = self.credentials["developer_token"]
        url = "{}/{}/customers/{}/googleAds:search".format(ADS_URL, self.api_version, customer_id)
        return self.call("POST", url, {"query": query}, extra).get("results", [])


def read_account(google, account, report, log=print):
    """(name, currency, rows) for one account. Reads only."""
    manager = report["login_customer_id"]
    info = google.ads(account["id"],
                      "SELECT customer.descriptive_name, customer.currency_code FROM customer LIMIT 1",
                      manager)
    customer = (info[0].get("customer") if info else None) or {}
    name = account["name"] or customer.get("descriptiveName") or account["id"]
    currency = customer.get("currencyCode", "")
    search_query, pmax_query = queries(report["top_n"])
    search_rows = parse_rows(google.ads(account["id"], search_query, manager), "searchTermView")
    try:
        pmax_rows = parse_rows(google.ads(account["id"], pmax_query, manager),
                               "campaignSearchTermView")
    except TermsheetError as err:
        # An account with no Performance Max campaign still gets its Search report.
        pmax_rows = []
        log("  ! {}: Performance Max terms skipped: {}".format(name, err))
    return name, currency, top_terms(search_rows, pmax_rows, report["top_n"])


def create_sheet(google, title, rows, language, currency):
    sheet = google.call("POST", SHEETS_URL, {"properties": {"title": title}})
    sheet_id = sheet["spreadsheetId"]
    tab_id = sheet["sheets"][0]["properties"]["sheetId"]
    values = [[head.format(cur=currency) for head in HEADERS[language]]] + rows
    # RAW: a term that starts with "=" stays text and is never run as a formula.
    google.call("PUT", "{}/{}/values/A1?valueInputOption=RAW".format(SHEETS_URL, sheet_id),
                {"values": values})
    google.call("POST", "{}/{}:batchUpdate".format(SHEETS_URL, sheet_id), {"requests": [
        {"repeatCell": {
            "range": {"sheetId": tab_id, "startRowIndex": 0, "endRowIndex": 1},
            "cell": {"userEnteredFormat": {
                "textFormat": {"bold": True, "foregroundColor": {"red": 1, "green": 1, "blue": 1}},
                "backgroundColor": {"red": 0.18, "green": 0.42, "blue": 0.67}}},
            "fields": "userEnteredFormat(textFormat,backgroundColor)"}},
        {"updateSheetProperties": {
            "properties": {"sheetId": tab_id, "gridProperties": {"frozenRowCount": 1}},
            "fields": "gridProperties.frozenRowCount"}},
        {"autoResizeDimensions": {"dimensions": {
            "sheetId": tab_id, "dimension": "COLUMNS", "startIndex": 0, "endIndex": 7}}},
    ]})
    return sheet_id, "https://docs.google.com/spreadsheets/d/{}".format(sheet_id)


def share_sheet(google, sheet_id, recipients, link_sharing):
    """Edit access for each recipient. Anyone-with-the-link only if the config asks."""
    base = "{}/{}/permissions".format(DRIVE_URL, sheet_id)
    if link_sharing:
        google.call("POST", base, {"type": "anyone", "role": "writer", "allowFileDiscovery": False})
    for address in recipients:
        body = {"type": "user", "role": "writer", "emailAddress": address}
        try:
            google.call("POST", base + "?sendNotificationEmail=false", body)
        except TermsheetError:
            # An address with no Google account can only be invited with a notification.
            google.call("POST", base + "?sendNotificationEmail=true", body)


def send_mail(google, recipients, subject_line, body_html):
    message = email.mime.multipart.MIMEMultipart("alternative")
    message["To"] = ", ".join(recipients)
    message["Subject"] = subject_line
    message.attach(email.mime.text.MIMEText(body_html, "html", "utf-8"))
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
    return google.call("POST", GMAIL_URL, {"raw": raw})["id"]


# --- state: one mail per report per month -----------------------------------

def report_key(report):
    return ",".join(sorted(account["id"] for account in report["accounts"]))


def load_state(path, month):
    """The report keys already mailed in `month`. Another month's marks are dropped."""
    try:
        with open(path, encoding="utf-8") as handle:
            state = json.load(handle)
    except (FileNotFoundError, ValueError):
        return set()
    if not isinstance(state, dict) or state.get("month") != month:
        return set()
    return set(state.get("sent") or [])


def save_state(path, month, sent):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"month": month, "sent": sorted(sent)}, handle, indent=2)
        handle.write("\n")


# --- run --------------------------------------------------------------------

def run(config, google, today, state_path, only=None, dry_run=False, log=print):
    """Returns the number of mails sent. In a dry run nothing is created, shared or sent."""
    year, month = previous_month(today)
    run_month = "{}-{:02d}".format(today.year, today.month)
    reports = config["reports"]
    if only:
        wanted = only.strip().lower()
        reports = [r for r in reports if any(
            wanted in (a["name"] or "").lower() or wanted == a["id"] for a in r["accounts"])]
        if not reports:
            raise TermsheetError("no account matches --only {!r}".format(only))
    sent = load_state(state_path, run_month)
    if dry_run:
        log("DRY RUN: nothing will be created, shared, mailed or saved.")
    mails = 0
    for report in reports:
        key = report_key(report)
        if not only and not dry_run and key in sent:
            log("report {}: already mailed in {}, skipped".format(key, run_month))
            continue
        label = month_label(year, month, report["language"])
        links = []
        for account in report["accounts"]:
            name, currency, rows = read_account(google, account, report, log)
            log("{}: {} rows".format(name, len(rows)))
            if dry_run or not rows:
                # No terms last month (paused or new account): no empty sheet, no mail.
                continue
            sheet_id, url = create_sheet(google, sheet_title(name, label), rows,
                                         report["language"], currency)
            log("  sheet created: {}".format(url))
            share_sheet(google, sheet_id, report["recipients"], config["link_sharing"])
            links.append((name, url))
        if not links:
            continue
        send_mail(google, report["recipients"],
                  subject(report["language"], label, [name for name, _ in links], report["top_n"]),
                  mail_html(report["language"], label, links, report["top_n"],
                            config["sender_name"]))
        mails += 1
        log("  mail sent to {} recipient(s)".format(len(report["recipients"])))
        if not only:
            # Saved after each mail: a later failure never makes this one go out twice.
            sent.add(key)
            save_state(state_path, run_month, sent)
    log("DRY RUN done." if dry_run else "done: {} mail(s) sent.".format(mails))
    return mails


# --- credentials ------------------------------------------------------------

def load_credentials(environ, token_path):
    """From the environment (GitHub Actions) or the file `auth` wrote (your machine)."""
    saved = {}
    try:
        with open(token_path, encoding="utf-8") as handle:
            saved = json.load(handle)
    except (FileNotFoundError, ValueError):
        pass
    credentials = {
        "client_id": environ.get("GOOGLE_CLIENT_ID") or saved.get("client_id"),
        "client_secret": environ.get("GOOGLE_CLIENT_SECRET") or saved.get("client_secret"),
        "refresh_token": environ.get("GOOGLE_REFRESH_TOKEN") or saved.get("refresh_token"),
        "developer_token": environ.get("GOOGLE_DEV_TOKEN") or None,
    }
    missing = [name for name in ("client_id", "client_secret", "refresh_token")
               if not credentials[name]]
    if missing:
        raise TermsheetError(
            "missing {}. Run `python3 termsheet.py auth`, or set GOOGLE_CLIENT_ID, "
            "GOOGLE_CLIENT_SECRET and GOOGLE_REFRESH_TOKEN.".format(", ".join(missing)))
    return credentials


def consent_url(client_id, redirect_uri, state, verifier):
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent",
        "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
    })


def auth(client_id, client_secret, token_path, transport=urllib_transport,
         open_browser=webbrowser.open, log=print, wait_seconds=300):
    """Ask for consent in the browser and save the refresh token. It is never printed."""
    state, verifier = secrets.token_urlsafe(16), secrets.token_urlsafe(64)
    answer = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if query.get("state", [""])[0] == state:
                answer["code"] = query.get("code", [""])[0]
                answer["error"] = query.get("error", [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"termsheet: you can close this tab and go back to the terminal.")

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    try:
        redirect_uri = "http://127.0.0.1:{}".format(server.server_address[1])
        url = consent_url(client_id, redirect_uri, state, verifier)
        log("Open this address and allow access:\n\n{}\n".format(url))
        open_browser(url)
        deadline = time.time() + wait_seconds
        server.timeout = 1
        while not answer and time.time() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if not answer.get("code"):
        raise TermsheetError("no consent received: {}".format(answer.get("error") or "timed out"))
    status, body = transport("POST", TOKEN_URL,
                             {"Content-Type": "application/x-www-form-urlencoded"},
                             urllib.parse.urlencode({
                                 "client_id": client_id, "client_secret": client_secret,
                                 "code": answer["code"], "code_verifier": verifier,
                                 "grant_type": "authorization_code", "redirect_uri": redirect_uri,
                             }).encode())
    if status != 200:
        raise TermsheetError("Google refused the code: {}".format(error_text(body)))
    refresh_token = json.loads(body).get("refresh_token")
    if not refresh_token:
        raise TermsheetError("Google sent no refresh token. Remove termsheet's access at "
                             "myaccount.google.com/permissions and run auth again.")
    descriptor = os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump({"client_id": client_id, "client_secret": client_secret,
                   "refresh_token": refresh_token}, handle, indent=2)
        handle.write("\n")
    log("Saved to {} (only you can read it). Do not commit this file.".format(token_path))


def main(argv=None):
    here = os.path.dirname(os.path.abspath(__file__))
    parser = argparse.ArgumentParser(prog="termsheet", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="read, write the sheets, mail the links")
    run_parser.add_argument("--config", default=os.path.join(here, "config.json"))
    run_parser.add_argument("--only", help="one account, by part of its name or by its id")
    run_parser.add_argument("--dry-run", action="store_true",
                            help="read everything, create nothing")
    auth_parser = commands.add_parser("auth", help="one time: get a refresh token")
    auth_parser.add_argument("--client-id", default=os.environ.get("GOOGLE_CLIENT_ID"))
    auth_parser.add_argument("--client-secret", default=os.environ.get("GOOGLE_CLIENT_SECRET"))
    args = parser.parse_args(argv)
    token_path = os.path.join(here, TOKEN_FILE)
    try:
        if args.command == "auth":
            if not args.client_id or not args.client_secret:
                raise TermsheetError("set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET first. "
                                     "The README says where they come from.")
            auth(args.client_id, args.client_secret, token_path)
            return 0
        config = load_config(args.config)
        google = Google(load_credentials(os.environ, token_path),
                        api_version=config["api_version"])
        dry = args.dry_run or os.environ.get("TERMSHEET_DRY_RUN") == "1"
        run(config, google, datetime.date.today(), os.path.join(here, STATE_FILE),
            only=args.only or None, dry_run=dry)
        return 0
    except TermsheetError as err:
        print("termsheet: {}".format(err), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
