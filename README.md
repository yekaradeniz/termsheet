# termsheet

Last month's Google Ads search terms, in a Google Sheet, in your client's inbox. Every month, with no one remembering to do it.

<p>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/python-3.8%2B-brightgreen" alt="Python 3.8 or newer">
  <img src="https://img.shields.io/badge/dependencies-none-lightgrey" alt="No dependencies">
  <img src="https://img.shields.io/badge/Google%20Ads-read--only-d97706" alt="Read-only on Google Ads">
</p>

<p>
  <img src="docs/sheet.svg" width="880" alt="Example of the Google Sheet termsheet creates: search terms with campaign, clicks, cost, average CPC, impressions and conversions, and two terms marked in red by the client">
</p>

A drawing of the sheet with example data, not a screenshot of a real account.

On the 1st of the month termsheet does four things for each account:

1. Reads the top 250 search terms of the previous month by cost. Search, Shopping and Performance Max together.
2. Writes them to a new Google Sheet: term, campaign, clicks, cost, average CPC, impressions, conversions.
3. Gives the recipients edit access to that sheet.
4. Mails them the link, with one request: mark the terms you do not want in red.

You exclude the red rows. That is the whole loop, and it is the part of account hygiene that gets skipped when it depends on memory.

## What it does not do

- **It does not change your Google Ads account.** It sends two kinds of request to Google Ads: a `SELECT` for the account name and a `SELECT` for search terms. Nothing is installed inside Google Ads. A test fails if a write call is ever added.
- **It does not read your mail or your Drive.** It asks for three permissions: read Google Ads (`adwords`), send mail (`gmail.send`), and create files it can then share (`drive.file`). With `drive.file` it sees only the sheets it created.
- **It does not mail twice.** Each report is marked when its mail goes out. A second run in the same month skips it.

## What a run looks like

```text
$ python3 termsheet.py run --dry-run
DRY RUN: nothing will be created, shared, mailed or saved.
Example Store: 250 rows
Second Brand: 250 rows
DRY RUN done.
```

Without `--dry-run`:

```text
Example Store: 250 rows
  sheet created: https://docs.google.com/spreadsheets/d/...
  mail sent to 2 recipient(s)
done: 1 mail(s) sent.
```

## Setup

You need Python 3.8 or newer and a Google account that can see the Google Ads accounts. Nothing is installed with `pip`.

The Google side is the long part. Google asks every tool that reads Google Ads from outside to have its own Cloud project. You do it once.

### 1. A Google Cloud project

1. Create a project at [console.cloud.google.com](https://console.cloud.google.com). Billing is not required.
2. Enable four APIs in it: Google Ads API, Google Sheets API, Google Drive API, Gmail API.
3. Open the [Google Ads API overview page](https://console.cloud.google.com/google/ads-apis/overview) and choose "Apply for access". Explorer access is enough: it allows 2,880 operations a day, and termsheet uses 3 per account per month.

Since September 2026 Google ties access to the Cloud project. You do not need a developer token or a manager account.

### 2. An OAuth client

1. In the same project, set up the OAuth consent screen. User type: External.
2. Add these three scopes: `.../auth/adwords`, `.../auth/drive.file`, `.../auth/gmail.send`.
3. Set the publishing status to "In production". Google expires the refresh token of an app in "Testing" after 7 days, and your report would stop in its second week.
4. Create credentials: OAuth client ID, application type "Desktop app". Note the client ID and the client secret.

### 3. Sign in once

```bash
export GOOGLE_CLIENT_ID="your client id"
```

```bash
export GOOGLE_CLIENT_SECRET="your client secret"
```

```bash
python3 termsheet.py auth
```

Your browser opens Google's consent page. After you allow access, the refresh token is saved to `termsheet_token.json`, readable only by you. It is never printed. Git ignores that file.

### 4. Say which accounts and who gets the mail

```bash
cp config.example.json config.json
```

```json
{
  "sender_name": "Your Name",
  "top_n": 250,
  "link_sharing": false,
  "login_customer_id": "",
  "reports": [
    {
      "accounts": [{"id": "123-456-7890", "name": "Example Store"}],
      "recipients": ["client@example.com"],
      "language": "en"
    }
  ]
}
```

| Key | Meaning |
|---|---|
| `reports` | One entry is one mail. Several accounts in one entry go out as one mail with one link each. |
| `accounts[].id` | The Google Ads customer id. |
| `accounts[].name` | Optional. Left out, the account's own name is used. |
| `recipients` | They get edit access to the sheet and the mail. |
| `language` | `en` or `tr`. Sets the sheet headers and the mail text. |
| `top_n` | How many terms. 1 to 10000. Can be set per report. |
| `login_customer_id` | Your manager account id, if you reach the account through one. Can be set per report. |
| `link_sharing` | `true` lets anyone with the link edit the sheet. The default is `false`: only the recipients can open it. |
| `sender_name` | The name under "Best regards". |

Git ignores `config.json`, because it holds your clients' addresses.

### 5. Try it, then run it

```bash
python3 termsheet.py run --dry-run
```

The dry run reads every account and prints the row counts. It creates no sheet and sends no mail. When the counts look right:

```bash
python3 termsheet.py run
```

## Run it every month

**On your own machine.** One cron line, 08:00 on the 1st:

```text
0 8 1 * * cd /path/to/termsheet && python3 termsheet.py run
```

**On GitHub Actions.** Keep a private copy of this repository, copy [`examples/github-actions.yml`](examples/github-actions.yml) to `.github/workflows/termsheet.yml`, and add four repository secrets: `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REFRESH_TOKEN` and `TERMSHEET_CONFIG` (the content of your `config.json`). The workflow commits the month mark, so a second trigger mails nobody.

GitHub can start a scheduled run hours late. If the hour matters to you, trigger the workflow from an external scheduler.

## When something fails

termsheet prints Google's own reason and stops. The common ones:

| Message | Cause |
|---|---|
| `Google refused the refresh token` | The token expired or was revoked. Run `auth` again. If it happens every week, the consent screen is still in "Testing". |
| `USER_PERMISSION_DENIED` | The signed-in user cannot see that account, or `login_customer_id` is missing or wrong. |
| `CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION` | The Cloud project has Test access only. Apply for Explorer access. |
| `Performance Max terms skipped` | A note, not a failure. The Search report still goes out. |

A failure in one report never resends another. Reports mailed before the failure stay marked, and the next run sends only the rest.

To send one account again in the same month:

```bash
python3 termsheet.py run --only "Example Store"
```

## How it was checked

- 43 tests, about 2 seconds, standard library only: `python3 -B -m unittest discover -s tests`.
- The suite leaves no file behind. Measured at 0 leftovers for the full run, a single file and a single test. A run killed by a signal is cleaned up by the next one.
- On 2026-12-07 the read path was run against three live accounts, two under a manager account and one under a second manager. It returned 250, 250 and 500 rows, Performance Max terms included, with no developer token sent.
- The `auth` command is tested against a local stand-in for Google. It has not yet been run against Google's real consent page.

## License

MIT. See [LICENSE](LICENSE).

Built by [Yunus Emre Karadeniz](https://github.com/yekaradeniz) at [Directz](https://directz.net).
