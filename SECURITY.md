# Security and privacy

Keep the public checkout separate from the operating directory. Review staged changes with `git diff --cached`. Channel maps live in tracked Python files. Never publish session databases, phone numbers, channel IDs, private signals, account details, tokens, logs or position snapshots.

Set `DASHBOARD_HOST=127.0.0.1` explicitly. With a token and no explicit host the dashboard can bind to all interfaces. Keep metrics and auxiliary dashboards private. Treat dashboard URLs containing keys as credentials.

External parsing can send signal text and context to provider APIs. Check channel permissions and provider settings before supplying keys. Use invented records for tests.

## Reporting

Use the repository Security tab's private reporting option if available. Otherwise ask the maintainer for a private channel without publishing technical details. Include the revision, affected component, impact and a sanitized reproduction.

For a suspected leak, revoke affected sessions, rotate credentials and inspect account activity immediately. Removing a file from a new commit leaves older revisions accessible.
