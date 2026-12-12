# EnvPort

[![tests](https://github.com/jerrygeorge360/envport/actions/workflows/tests.yml/badge.svg)](https://github.com/jerrygeorge360/envport/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Let your AI assistant manage your server's `.env` files without ever seeing your secrets.**

Updating a `.env` file on a server usually means looking up the address, SSHing in,
finding the right folder and editing carefully, then hoping you didn't touch the wrong
environment. Ask an AI assistant to do it for you and it reads every password in the file.

EnvPort handles that work for you. You save each server once, under a short name like
`my-app staging`. After that, you or your assistant (Claude, Codex or any other MCP
client) can check, download, compare and update its `.env` file. The secret values stay
inside EnvPort, and the results show only key names, counts and file locations.

```text
You:        What's different between my local .env and staging?
Assistant:  DB_PASSWORD has a different value, and NEW_FLAG exists only locally.
            Two other keys match. Want me to preview the update?
```

The assistant learned *which* keys differ, but never *what* the values are.

## What you can do

- **Check you're on the right server.** EnvPort connects over SSH and confirms the
  environment (for example `APP_ENV=staging`) before it does anything else.
- **Download a copy of a `.env` file.** It's saved to a private folder outside your
  code, never inside a Git repository.
- **Compare two `.env` files.** See which keys were added, removed or changed, without
  showing any values.
- **Change a secret without showing it to anyone.** Ask your assistant to *"update
  STRIPE_SECRET on staging"*. A password box pops up on your screen, you type the new value,
  and it goes straight to the server. You can also save it in your keychain for next time.
- **Update a `.env` file safely.** You always get a preview first. When you apply the
  change, EnvPort backs up the old file and refuses to continue if someone else changed
  it in the meantime.
- **Start deployments and builds.** Trigger a GitHub Actions workflow or a local build
  task, then check its progress later.

## Requirements

- Linux or macOS, with Python 3.10 or newer, SSH and Git. On Windows, use WSL
  ([see below](#windows-use-wsl)).
- On the server: Linux with Python 3.6 or newer, and Git.
- For deployments: the [GitHub CLI](https://cli.github.com/) (`gh`), signed in.
- For secret popups on Linux: `zenity` (GNOME) or `kdialog` (KDE). macOS needs nothing extra.
- For saving secrets in your keychain: the optional `keyring` package. From the EnvPort
  folder, run `python3 -m venv .venv && .venv/bin/pip install '.[keyring]'`.
  On Linux this uses your desktop's keyring (GNOME Keyring or KWallet); on macOS, Keychain.

Everything else works with no extra packages.

### Windows: use WSL

EnvPort doesn't run directly on Windows yet. Its privacy checks depend on Linux and macOS
file permissions, which Windows handles differently. Rather than run with weaker
protection, it supports Windows through
[WSL](https://learn.microsoft.com/windows/wsl/install), which runs Linux inside Windows.

> **Not yet tested.** We expect the steps below to work, but nobody has confirmed them on
> a real Windows machine. If you try them, please open an issue to say how it went.

1. Install WSL with Ubuntu. In PowerShell, run `wsl --install`, then restart.
2. Open Ubuntu and install the tools: `sudo apt install python3 python3-venv git openssh-client zenity`.
3. Inside Ubuntu, set up your SSH keys and clone EnvPort. Then follow
   [Get started](#get-started) as on Linux.
4. Run your AI assistant inside Ubuntu too, so it can reach EnvPort. With VS Code, use the
   WSL extension and open the folder from Ubuntu.

What to expect:

- **Popups** should appear as normal windows on Windows 11, which displays Linux apps
  automatically. On Windows 10 there is usually no display, so EnvPort will refuse to open
  a popup. Use `--from-secret` with a value saved by `envport secret set` instead.
- **Saving to a keychain** usually won't be offered, because WSL doesn't run a Linux keychain
  by default. Popups still work; the value is used once.
- **Keep your files inside Ubuntu** (for example `~/projects`), not under `/mnt/c/`. Windows
  drives don't support the file permissions EnvPort uses to keep downloaded copies private.

Native Windows support would be a welcome contribution; see [CONTRIBUTING.md](CONTRIBUTING.md).

## Get started

**1. Get EnvPort.** Clone this repository and check what your computer has:

```bash
git clone https://github.com/jerrygeorge360/envport.git
cd envport
./bin/envport doctor
```

`doctor` lists what EnvPort needs, marks anything missing, and shows the exact command
to install it on your system. It never installs anything itself.

**2. Describe your server.** Copy [`examples/sample/staging.json`](examples/sample/staging.json)
to your home folder (for example `~/my-app-staging.json`) and fill in your own details:

```json
{
  "ssh": {"host": "staging.example.com", "user": "deploy"},
  "remote_root": "/srv/my-app",
  "expected_env": {"APP_ENV": "staging"}
}
```

- `remote_root` is the folder on the server that holds the `.env` file.
- `expected_env` is how EnvPort makes sure it's talking to the right environment. If
  the server's `.env` doesn't say `APP_ENV=staging`, EnvPort stops.

This file holds no passwords. Use your normal SSH keys; EnvPort never asks for them.

**3. Save the profile and try it:**

```bash
./bin/envport profiles install my-app staging ~/my-app-staging.json
./bin/envport status my-app staging
./bin/envport config pull my-app staging
```

`status` confirms the connection and environment. `config pull` downloads a copy of
the `.env` file and shows where it was saved, without displaying its contents.

If something doesn't work, run `./bin/envport doctor my-app staging`. It also checks the
server: the connection, Python and Git there, the folder, and that the `.env` matches the
environment you expect. Each problem comes with a suggested fix.

To change a single key, use `config set`. For a secret, add `--prompt` and type the value
into the popup that appears:

```bash
./bin/envport config set my-app staging STRIPE_SECRET --prompt --apply
```

For bigger changes, edit the downloaded copy and preview the change. Then run the same command
again with `--apply`:

```bash
./bin/envport config push my-app staging --source /path/to/copy.env
./bin/envport config push my-app staging --source /path/to/copy.env --apply
```

## Use it with Claude or Codex

EnvPort includes an MCP server, so your assistant can use the same commands. For
Claude Code, run this from the EnvPort folder:

```bash
claude mcp add --transport stdio envport -- "$PWD/bin/envport" mcp
```

For Codex and other clients, see the [setup guide](docs/USAGE.md#codex-and-claude-mcp).
Then ask in plain language, for example *"Is staging's .env in sync with my local copy?"*

Builds and deployments run in the background, so your assistant can start one and
check back later. If something is missing, your assistant can run the doctor check, explain
what to install, and run the install command once you approve it.

## Good to know

- **Updates replace the whole file.** Keys that exist only on the server are removed,
  which the preview shows. EnvPort doesn't restart your app; reload it the way you
  normally would.
- **Downloaded copies are real secrets.** They're saved privately, but they're plain
  text. Treat them like the original file.
- **EnvPort is a safety net, not a vault.** It keeps secrets out of its own output.
  An assistant with unrestricted access to your computer could still open files
  through other tools. Give your assistant only the permissions it needs.
- **Settings stored elsewhere aren't included.** EnvPort works only with the `.env`
  file, not with values in a database or a secrets manager.

## Learn more

- [Usage guide](docs/USAGE.md): every command, saving credentials, background tasks and troubleshooting.
- [How it works](docs/ARCHITECTURE.md): the design and the safety rules behind it.
- [Changelog](CHANGELOG.md): what changed in each release.
- [Contributing](CONTRIBUTING.md): how to help. AI coding agents should also read [AGENTS.md](AGENTS.md).

Found a security problem? Please report it privately as described in [SECURITY.md](SECURITY.md),
rather than opening a public issue.

EnvPort is released under the [MIT License](LICENSE).
