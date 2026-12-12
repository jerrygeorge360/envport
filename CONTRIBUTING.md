# Contributing to EnvPort

Thanks for helping. EnvPort handles files full of credentials, so the bar for
changes is "no secret value can reach output", ahead of features or convenience.

## Getting set up

You need Python 3.10+ and Git, on Linux or macOS. The core has no dependencies.

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[keyring]'
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Run the tests before you start, and again before opening a pull request.
CI runs them on Linux and macOS for every supported Python version.

## Ground rules

- **Never print secret values.** Receipts may contain key names, counts, paths and
  status codes only. Do not print subprocess output, exception text, tracebacks or
  stable hashes of values; providers can embed credentials in any of them.
- **Errors use static messages.** Raise `OpsError` with a fixed code and message.
  Never interpolate user input or remote data into it.
- **CLI and MCP are thin adapters.** Put behaviour in `Operations`, then expose it
  through both. Never add logic that exists only in the MCP server.
- **The remote program must stay Python 3.6 compatible.** It runs on older servers.
- **Fail closed.** When a safety check cannot get a clear answer, refuse.
- **Use fake data in tests.** Generate temporary fixtures; never add real
  credentials, `.env` files or server details, even masked.
- **Add a regression test** for every bug fix and every new safety rule.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the design and trust model.

## Pull requests

- Keep each pull request to one change, with a short description of why.
- Update the docs and add an entry under "Unreleased" in [CHANGELOG.md](CHANGELOG.md).
- Do not test against production servers. Live checks should use read-only commands
  (`status`, `config diff`, `config pull`, `deploy status`).

## Security issues

Please report vulnerabilities privately, as described in [SECURITY.md](SECURITY.md).
