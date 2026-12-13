# Maintenance guide

Start with a public issue containing the Python version, OS, revision, a synthetic input and expected versus observed behavior. Use [private reporting](SECURITY.md) for sensitive issues. Review the [MIT License](LICENSE) and only submit code you have permission to contribute.

For a change, work in a clean checkout, add a focused regression case and run `python tools/check.py`. Keep historical stubs inside tests/. Describe behavior on message edits, duplicate delivery and restart when relevant. Document any configuration changes and rollback steps.

Before release, review the diff for private data, confirm CI results and verify Windows integration on an isolated demo account. Record exactly which checks ran and any unverified behavior in the release notes.
