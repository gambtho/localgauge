# Contributing

Localgauge is an experimental measurement project. Preserve existing result numbers and provenance unless a new run intentionally replaces an old result. Small, focused pull requests are easiest to review.

## Before a pull request

Run the standard checks from the repository root:

```bash
python3 -m unittest discover
python3 scripts/check_home_paths.py
bash -n profiles/pi-local/pi-local
bash -n scripts/pre-push-public-privacy
node --check bench/pi_fetch_capture.cjs
```

Result writers must keep machine-specific home prefixes out of committed JSON. Add a regression test when changing result serialization, redaction, or capture handling.

## Optional private-term pre-push hook

The repository includes an opt-in privacy hook. Configure a denylist path outside the repository, then copy or symlink the script as your Git pre-push hook:

```bash
export LOCALGAUGE_PUBLIC_DENYLIST=/absolute/path/outside/the/repository
ln -s "$(pwd)/scripts/pre-push-public-privacy" .git/hooks/pre-push
```

The hook fails if a tracked file contains an absolute home path or any entry from the configured list. It does not print the entries. Keep the list private and do not commit it.

## Reporting a security issue

Do not open a public issue for a credential exposure or another security-sensitive report. Contact the repository owner through a private GitHub channel and include the affected file and revision. See the README for public hygiene expectations and non-sensitive contribution topics.
