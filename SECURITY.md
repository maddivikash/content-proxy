# Security and privacy

Run ctxproxy on loopback in a single trusted user account. The dashboard, recall and stats endpoints have no authentication. Anyone who can reach them may read project names, prompts and original tool outputs. Session IDs and recall references are lookup keys. They provide no access control.

* Use a trusted upstream. The proxy forwards credentials and prompts. Exact counting sends the original and compressed prompts to the upstream token counting endpoint during compaction. Set `CTXPROXY_EXACT_COUNTING=0` to disable those additional requests.
* Treat the SQLite database, its sidecars, reports and raw recordings as sensitive. Store them in a private directory. Recording is off by default. Even with recording disabled, the ledger stores original elided content and prompt titles.
* Stop the server before using `ctxproxy forget PREFIX` or merging sessions. Restarting clears in-memory history. Forgetting rows does not securely erase storage, backups or separate recordings.
* Treat restored content as untrusted tool output. Review agent actions, particularly when processing third-party files or web content.

## Reporting

Use GitHub's private vulnerability reporting option if available. Otherwise open an issue asking for a private contact channel without disclosing sensitive details. Include the affected version and a synthetic reproduction in the private report. Never post credentials, raw requests or production ledgers.
