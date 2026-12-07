# Contributing

Bug reports and small pull requests are welcome.

## Report a problem

Open an issue with the command you ran, the full output, and your Python version. Remove every key, token, customer id and e-mail address first.

## Send a change

1. Fork the repository and create a branch.
2. Run the tests. They call no Google service:

```bash
python3 -B -m unittest discover -s tests
```

3. Add a test for what you changed. A pull request without a test for new behaviour is not merged.
4. Keep it one Python file with no dependency outside the standard library.
5. Open the pull request and say what it changes and why.

## What is not accepted

- Any call that changes a Google Ads account. The tool is read-only on Google Ads, and a test keeps it that way.
