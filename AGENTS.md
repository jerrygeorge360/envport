# Guidance for AI coding agents

This file is for Claude, Codex and other agents working on EnvPort's code.
Read [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) first;
their rules apply to you too. The points below matter most for agents.

## Secrets

- Never read real `.env` files, snapshots, keyring values or private keys into your
  context or tool output, including to "check" something or reconstruct context.
- Secret transfers happen inside the tool. Receipts contain key names, counts, paths
  and status only.
- Never print subprocess stdout/stderr, exception repr/tracebacks or stable value hashes.
- Do not load remote environment values into your own process.

## Design

- Keep CLI and MCP as adapters over `Operations`; never implement separate logic in MCP.
- Profiles are trusted executable configuration (tasks can run code). They hold
  references, never secrets.
- EnvPort reduces routine exposure. It is not an isolation boundary against
  unrestricted agents running as the same user; do not claim otherwise in docs.

## Verification

From the repository root:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

- Run the tests before and after every change, and add a focused regression test.
- Use generated temporary fixtures only.
- Never push configuration or trigger a deployment just to test the tool, and make no
  production writes. Live checks use `status`, `config diff`/`pull` and `deploy status`.
- Add an "Unreleased" entry to CHANGELOG.md for user-visible changes.
