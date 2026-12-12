# Changelog

All notable changes to EnvPort are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[semantic versioning](https://semver.org/).

## [Unreleased]

### Added

- `config set` (CLI) and `config_set` (MCP): change one key on the server. Secrets come
  from the OS keyring with `--from-secret`, so an AI assistant can update a secret without
  ever seeing it. Previews by default and uses the same checks, lock and backup as `config push`.
- `config set --prompt` (MCP `prompt: true`): when applying, a desktop popup asks you for the
  value and can save it in your keychain, so an assistant can update a secret in one smooth
  step without seeing it. Works on macOS (osascript) and Linux (zenity or kdialog).
- `envport doctor` (MCP `doctor`): checks this computer and, optionally, a server, and
  shows the exact command to fix anything missing. It never installs anything itself.

### Changed

- Errors now name the problem instead of a generic failure: `SSH_NOT_INSTALLED`,
  `SSH_TIMEOUT`, `REMOTE_PYTHON_MISSING`, `REMOTE_PYTHON_FAILED`, `INVALID_RECEIPT`,
  `GH_NOT_INSTALLED`, `GH_NOT_SIGNED_IN`, `KEYRING_NOT_INSTALLED` and, for background
  tasks, `COMMAND_NOT_FOUND`. Server-side errors explain what to check.
- `doctor` now explains a failed environment check: which expected keys are missing or
  hold a different value, or why the `.env` can't be read (for example a duplicate key and
  its line number). Key names and line numbers only, never values. Parse errors from
  `config push`/`diff` also include the line number.

## [0.1.0]

First public release.

### Added

- Named project/environment profiles with SSH host-key verification.
- `config pull`: private, exact-byte `.env` snapshots stored outside Git worktrees.
- `config diff`: compares local and remote configuration, returning key names only.
- `config push`: preview by default; `--apply` verifies the target environment, locks
  competing writers, keeps a private remote backup and replaces the file atomically.
- Detached local tasks with OS-keyring credential injection, status and watch.
- GitHub Actions workflow triggers and deployment status without raw logs.
- An MCP server for Codex, Claude and other clients, with nine tools.

### Security

- A push keeps the original `.env` mode and group, so a web server reading the
  file through group permissions keeps access.
- The remote write lock is held on the application directory; no lock file is
  left in the checkout.
- Checks that keep snapshots and backups out of Git repositories fail closed when
  Git is missing or returns an unexpected error, including inside `.git` directories.
- Linux and macOS are supported. The keyring integration accepts only the Linux
  Secret Service and macOS Keychain backends.
