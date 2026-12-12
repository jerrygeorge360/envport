# Architecture and implementation decisions

```text
Human terminal / Codex / Claude
             |
       CLI or MCP adapter             no secret-valued tools
             |
         Operations                   one behavior implementation
       /      |       \
   Profiles   SSH      Job workers     deterministic execution
               |       |     \
          remote .env  gh    named local task
               |               |
       private snapshot       OS keyring -> child environment
             |
      JSON receipt with names/counts/status only
```

## Modules

- `safety`: static public errors, path checks, owner-only atomic files, dotenv parsing
  and key-name comparisons. Snapshot transfer preserves original bytes.
- `profiles`: validated JSON profiles and XDG locations. SSH destination components
  cannot introduce options or shell commands. No secret store in profile JSON.
- `remote`: a fixed Python program invoked with verified OpenSSH. Request data travels
  on stdin, not argv. Only the private transport receives configuration bytes and an
  internal revision digest; Operations never returns these fields.
- `operations`: public API used by CLI and MCP. Remote identity checks are mandatory
  for config operations; deployment start checks identity before triggering GitHub.
- `editing`: single-key edits for `config set`. Replaces only that key's lines, quotes values
  so dotenv readers take them literally, and re-parses the result to refuse any edit whose
  meaning differs from the request.
- `prompt`: desktop popups (osascript, zenity, kdialog) for `config set --prompt`. Wording is
  fixed and names the target; the typed value goes only to Operations. Fails closed with no
  display, on cancel and on timeout.
- `doctor`: local and remote setup checks with exact fix commands per package manager.
  Reports only validated version numbers and booleans; the remote check is a read-only
  operation of the embedded program. Never installs anything.
- `credentials`: OS keyring backend, presence checking and hidden interactive write.
  No plaintext fallback or model-facing read operation.
- `jobs`: detached workers and private JSON state. Child output goes to `/dev/null`;
  state does not contain argv, credentials or provider error messages.
- `mcp`: newline-delimited JSON-RPC over stdio. Tools call Operations; protocol errors
  never echo invalid argument payloads. Completion messages require client logging support.

## Trust and failure behavior

Profiles, the local user, task executables, remote host and installed client are trusted.
An unrestricted same-user process is not isolated. Secret values never need to be
displayed, but EnvPort is not a vault access-control boundary.

All externally sourced process diagnostics are discarded. Structured provider fields
are validated, not freely relayed. Expected identity values are non-secret metadata.
Key names and paths are deliberately public receipts; do not put secrets in their names.

Config push reads the original, compares the revision under an exclusive lock on the
application directory (no lock file is created), validates both old and incoming identity, writes a private backup, then fsyncs
and atomically renames the replacement. An external writer not using EnvPort's lock
can still race it; stop competing config editors when applying updates. No blind retry
after an ambiguous connection loss: recheck status/diff first.

Read-only status/pull do not take remote locks or create files. Checks that keep
snapshots and backups outside Git fail closed when Git is missing or returns an
unexpected error. They observe an atomic old
or new file when writers use rename. Inputs over 2 MiB, malformed/doubled dotenv keys,
symlinks and hard-linked config files are rejected. Remote Python 3.6 compatibility
supports older Linux servers.

Jobs persist through an MCP/terminal disconnect. Exit codes are the source of truth,
not a model's interpretation of logs. A timed-out child group is terminated. Lost
workers are reported as interrupted when detectable. There is no automatic retry of
mutating work. Keep tasks bounded; this is not a distributed queue or system supervisor.

## V1 boundaries

- No database changes, backups/restores or migrations.
- No export of application settings stored in databases or external secret managers.
- No raw SSH console or arbitrary command MCP tool.
- No plaintext credential-display command.
- No global client configuration edits or mandatory approvals beyond the caller's existing UI.
- No claim that an accepted GitHub trigger proves a successful rollout.
- No automatic pruning of private backups; operator chooses retention.

## Extension points

Additional projects supply profiles. Additional clients use MCP or CLI JSON receipts.
Add notification adapters without changing operation logic. Future DB workflows must
verify explicit target identity and be designed separately from config transfer.

Tests use temporary fake data. Never introduce actual credentials or production
configuration as test fixtures, even if masked in assertions.
