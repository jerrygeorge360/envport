# Security policy

EnvPort moves configuration files that usually contain credentials, so security
reports are welcome and taken seriously.

## Reporting a vulnerability

Please **do not open a public issue** for a security problem. Instead, use
GitHub's private vulnerability reporting ("Report a vulnerability" on the
repository's Security tab). Include:

- what you found and which version or commit it affects;
- steps to reproduce, using fake data only;
- the impact you expect (for example, a secret value appearing in output).

Never include real credentials, `.env` contents or server addresses in a report.
You should receive an acknowledgement within a few days.

## What counts as a vulnerability

EnvPort's goal is that secret values never appear in its CLI or MCP output, and
that configuration is only written to the environment a profile names. Examples
that are in scope:

- a secret value, or a stable hash of one, appearing in a receipt, error or log;
- a config push reaching a server or file whose identity checks should have failed;
- a way for profile or tool arguments to inject SSH options or shell commands;
- snapshots or backups created with permissions readable by other users.

Out of scope, as documented in the README: an unrestricted agent or process
running as the same user reading your files through other tools. EnvPort reduces
routine exposure; it is not an isolation boundary.

## Supported versions

Only the latest release receives fixes while the project is pre-1.0.
