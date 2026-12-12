# EnvPort usage guide

Reusable SSH, configuration and deployment operations for a terminal, Codex or Claude.
The tool handles configuration transfers internally and returns short JSON results.
Each project supplies its own server, environment and workflow settings.

## Start here

Requires local Python 3.10+, OpenSSH and Git. GitHub operations also need authenticated
`gh`. The remote host needs Python 3.6+ on Linux, plus Git for config-push backup
validation. The core has no Python dependencies.

From this directory, run:

```bash
./bin/envport doctor
./bin/envport --help
./bin/envport --profile-dir examples status sample staging
./bin/envport --profile-dir examples deploy status sample staging
```

The example profiles contain placeholder connection details and environment checks.
Replace the example hostnames, paths and key references before connecting.
Never disable SSH host verification to bypass a connection error.

For shorter commands, add this directory's `bin` to your shell PATH. Alternatively install
with `python3 -m pip install .` in an isolated environment. Optional keyring support:

```bash
python3 -m venv .venv
.venv/bin/pip install '.[keyring]'
.venv/bin/envport secret set sample-api-key
.venv/bin/envport secret status sample-api-key
```

Saved credentials are used by `config set --from-secret` and by local tasks.
`secret set` requires an interactive terminal and reads the value with hidden input.
The `bin/envport` launcher automatically uses this directory's `.venv` when present.
There is no secret-printing command and no plaintext keyring fallback. Linux requires an
unlocked Secret Service keyring and a working desktop D-Bus session. A headless session
without that service fails closed. Core SSH/config operations do not require keyring.

Credentials are saved under the `envport` keyring service.

## Checking your setup

`envport doctor` checks everything EnvPort needs and prints the exact fix for anything
missing, using your system's package manager (apt, dnf, pacman, zypper, apk or Homebrew):

```bash
./bin/envport doctor                     # this computer
./bin/envport doctor sample staging      # this computer and that server
./bin/envport doctor sample staging --json
```

- **Required** (✗): Python 3.10+, `ssh`, `git` and at least one profile. For a server: a
  working connection, Python 3.6+, Git, the `remote_root` folder, a `.env` file owned by the
  SSH user, and an environment matching `expected_env`.
- **Optional** (!): the GitHub CLI (signed in) for deployments, a popup tool for
  `config set --prompt`, and a keychain for saving secrets.
- Server checks are read-only. They report yes/no answers and the Python version, never
  values from the `.env`.
- `doctor` never installs anything. Your AI assistant can run it through MCP (the `doctor`
  tool), explain the results and, with your approval, run the suggested commands.

Errors from other commands name the problem: for example `SSH_NOT_INSTALLED`,
`REMOTE_PYTHON_MISSING`, `GH_NOT_SIGNED_IN` or `KEYRING_NOT_INSTALLED`. When the cause isn't
clear, they suggest running `envport doctor`.

## Profiles and paths

Install a profile once (no overwrite of an existing profile):

```bash
./bin/envport profiles install sample staging examples/sample/staging.json
./bin/envport profiles install sample production examples/sample/production.json
./bin/envport profiles list
./bin/envport status sample staging
```

Defaults follow XDG conventions:

| Content | Default location |
| --- | --- |
| Profiles | `~/.config/envport/profiles/PROJECT/ENVIRONMENT.json` |
| Secret snapshots | `~/.local/share/envport/snapshots/PROJECT/ENVIRONMENT/` |
| Background job receipts | `~/.local/share/envport/jobs/` |
| Additional credentials | OS keyring, service `envport` |

Use global `--profile-dir` and `--data-dir` before the command to override these paths.
Profiles are trusted configuration. Never put literal credentials in profiles, task arguments,
task names, file names or command-line arguments. Profile edits are local file edits;
configuration pull/push refers specifically to the remote `.env` file.

Every profile must assert an environment identifier: `APP_ENV`, `NODE_ENV`,
`ENVIRONMENT` or `DEPLOY_ENV`. Optional `APP_URL` and `DB_DATABASE` assertions further
pin the target. These are non-secret values; do not place secret keys in `expected_env`.

## Configuration without displaying values

```bash
./bin/envport config pull sample staging
./bin/envport config diff sample staging --source /private/path/snapshot.env
./bin/envport config push sample staging --source /private/path/reviewed.env
./bin/envport config push sample staging --source /private/path/reviewed.env --apply
```

- Pull prints a receipt with the destination and key count, never file contents. Exact
  source bytes, line endings and comments are preserved in the snapshot.
- Snapshots are owner-only `0600` files in `0700` directories outside Git worktrees.
  Existing destinations, symlinks and hard-linked input files are rejected.
- Diff and push previews return only changed, local-only and remote-only **key names**.
- Push defaults to preview. `--apply` verifies both current and incoming `APP_ENV` and
  configured `APP_URL`/`DB_DATABASE`, keeps a private remote backup, locks competing writes
  and rejects a remote revision changed since it was read. It replaces the whole file;
  remote-only keys will be removed. Review the preview first.
- Remote backups live under the remote user's `~/.local/share/envport/backups/`
  (`0700`, files `0600`), outside the application checkout and Git worktrees.
  The backup receipt identifies its path. Files are never returned to the model.
- A successful push does **not** reload application caches/workers. Use your existing
  deployment/runtime procedures deliberately after a configuration change.
- Missing `.env`, oversized files, duplicate keys and malformed quoting fail closed.
  Comparisons parse UTF-8 dotenv with quoted multiline values but do not resolve `${...}`
  variable interpolation. Identity fields must use literal values.

A snapshot contains only the `.env` file. Settings stored in a database or an external
secret manager are not included. Avoid copying production configuration wholesale into
development or staging.

## Changing one key, including secrets

`config set` changes a single key on the server without you editing a file.

**Easiest for secrets: a popup.** With `--prompt`, EnvPort opens a password box on your
desktop when you apply. You type the value there, and it goes straight to the server:

```bash
./bin/envport config set sample staging STRIPE_SECRET --prompt          # preview, no popup
./bin/envport config set sample staging STRIPE_SECRET --prompt --apply  # popup, then update
```

The popup always names the exact key, project and environment. It can also save the
value in your keychain (named `sample-staging-stripe-secret` unless you pass `--save-as`),
so you can reuse it later with `--from-secret`. Cancelling the popup changes nothing.

- Popups use `osascript` on macOS and `zenity` or `kdialog` on Linux. Without a desktop
  (for example over SSH), EnvPort refuses and suggests `envport secret set` instead.
- The keychain option appears only when a supported keychain is available.
- Unanswered popups close after three minutes without changing anything.

**Reusing a saved secret.** Save it in your keychain once (you type it hidden), then
refer to it by name:

```bash
./bin/envport secret set new-stripe-key
./bin/envport config set sample staging STRIPE_SECRET --from-secret new-stripe-key
./bin/envport config set sample staging STRIPE_SECRET --from-secret new-stripe-key --apply
```

For settings that aren't secret, pass the value directly:

```bash
./bin/envport config set sample staging APP_DEBUG --value false --apply
```

- Like `config push`, it previews by default. `--apply` uses the same environment checks,
  lock, backup and changed-since-read protection, and the receipt never contains the value.
- If the key exists, only its line is replaced (an `export ` prefix is kept; a trailing
  comment on that line is dropped). Otherwise it's added at the end. Every other line,
  comment and line ending stays exactly as it was.
- Values are written so that common dotenv readers (Laravel/phpdotenv, python-dotenv,
  Node dotenv) take them literally: plain when safe, otherwise in single quotes, so `$`
  and `#` are never interpreted. Values containing a line break, or both a single quote
  and characters that need quoting, are refused; edit the file for those.
- Identity keys named in the profile's `expected_env` (such as `APP_ENV`) can't be changed.
- `--value` appears in shell history and in an assistant's conversation. Use it only for
  values you'd be happy to see there; use `--from-secret` for everything else.

With an assistant, just ask: *"Update STRIPE_SECRET on staging."* It previews the change,
checks with you, then applies with a popup for you to type the value. It never sees the
value, and it should never ask you to paste a secret into the chat. If you saved the value
earlier, say *"…from new-stripe-key"* and no popup is needed.

## Background work and GitHub

Add a named task to a private profile (see `examples/sample/development.json`):

```json
{
  "argv": ["flutter", "build", "apk", "--debug"],
  "cwd": "/absolute/path/to/mobile",
  "timeout_seconds": 3600,
  "secret_env": {"SOME_API_KEY": "sample-api-key"}
}
```

Task credentials are resolved from the OS keyring inside the worker and injected into
the child environment. They are not returned through CLI or MCP.

```bash
./bin/envport task start sample development build
./bin/envport jobs status JOB_ID
./bin/envport jobs watch JOB_ID --timeout 60
./bin/envport deploy start sample staging
./bin/envport deploy status sample staging
```

Workers detach immediately; builds do not need continuous model activity. All raw task
stdout/stderr is discarded rather than guessed-at redaction. Receipts contain state,
timestamps, exit code or a static error code. Timeouts terminate the child process group.
Tasks are **local**; use existing CI for remote deployment. Configure only trusted tasks.

Deployment start uses the profile's registered workflow/ref and requires `workflow_dispatch`.
Its job succeeding means GitHub accepted the trigger. Use deployment status to confirm the
actual workflow result and commit. It lists five recent runs, without titles or raw logs;
it does not claim an exact run correlation when other deployments happen concurrently.

## Codex and Claude MCP

Both clients use the exact same stdio server:

```bash
/absolute/path/to/envport/bin/envport mcp
```

For Claude Code, from the EnvPort directory:

```bash
claude mcp add --transport stdio envport -- "$PWD/bin/envport" mcp
```

For Codex, add the equivalent entry using your client's MCP configuration UI or TOML:

```toml
[mcp_servers.envport]
command = "/absolute/path/to/envport/bin/envport"
args = ["mcp"]
```

With example profiles before installation, the arguments are
`["--profile-dir", "/absolute/path/to/envport/examples", "mcp"]`.
No credentials belong in MCP settings or client prompts. Register the server in your
chosen client; the project does not rewrite your global Codex/Claude configuration.

Tools: `doctor`, `environment_status`, `config_pull`, `config_diff`, `config_push`, `config_set`,
`deployment_status`, `deployment_start`, `task_start`, `job_status`, `job_watch`.

The stdio adapter follows the [MCP transport](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)
and [tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) specifications.
Clients enabling info-level MCP logging receive job completion notifications for jobs
started in that server session. Whether this wakes an agent depends on the client.
Portable fallback: `job_status` or bounded `job_watch`. Jobs survive client disconnection.

## Limits

This prevents routine secret exposure, **not** access by an unrestricted agent running
as your user. Such an agent can still read your private files/processes or run other tools.
No automatic Git commits, pushes, migrations or production changes are performed during
setup. Database tooling and encrypted snapshots are outside this release.

To work on EnvPort itself, see [CONTRIBUTING.md](../CONTRIBUTING.md).
