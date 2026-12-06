# termsheet

A monthly Google Ads search term report: one Python file, standard library only, Python 3.8+.

## MAIN LAW: leave no temporary file or folder behind

This applies to every agent, every session and every subagent working in this repository. It comes before every other rule here.

1. Delete every file and folder you created once it will not be used again: temp files, `mkdtemp`, `/tmp`, `$TMPDIR`, scratchpad, worktrees, repo copies, trial output.
2. Before deleting, be sure nothing still needs it: no running process, no later step, not a deliverable, not tracked by git, not made by someone else. If one answer is "yes" or "not sure", do not delete. Delete only what you created.
3. Tests get a temp folder from `tests/helpers.py` and nowhere else. `TermsheetTest.tmp` is removed when the test ends, the process root at exit, and stale roots older than one hour on the next import. `tests/test_hygiene.py` fails if a test file skips `helpers` or opens its own temp folder.
4. Before you say a job is done, count your own files in the temp folder and the scratchpad. If something unused is left, the job is not done.
5. When you run a subagent, write this law into its brief, count while it runs, and check what it left.

## Three promises, each kept by a test

1. **Read-only on Google Ads.** No mutate call, ever. `tests/test_readonly.py` fails on one.
2. **No private data in the repository.** No real email address, no real account id. Use `client@example.com` and `123-456-7890`. `tests/test_readonly.py` scans every file.
3. **No secret on screen.** `auth` writes the refresh token to a file with mode 600 and prints nothing secret. Error messages carry Google's reason, never a token.

## Before writing code, two questions

1. Does this need to exist? If the need is a guess, do not write it. Say so in one line.
2. Is it already in this file? Use the existing helper.

Never simplified away: config validation, the month mark that stops a second mail, the retry on temporary errors, the three promises above.

## Test command

```bash
python3 -B -m unittest discover -s tests
```

`-B` keeps `__pycache__` out of the repository. A single file runs the same way and is covered by the same cleanup: `python3 -B tests/test_termsheet.py`.

Measure leaks, do not assume them:

```bash
T=$(mktemp -d) && TMPDIR="$T/" python3 -B -m unittest discover -s tests; ls -A "$T"; rm -rf "$T"
```

The target is 0.

## Live check

`python3 termsheet.py run --dry-run` reads every account and creates nothing. Run it after any change to a query or to the HTTP code. Never run without `--dry-run` to test: a real run mails real people.
