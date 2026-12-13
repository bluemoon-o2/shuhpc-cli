# Authentication

Purpose: how `shuhpc` obtains credentials on a desktop and in headless/CI/agent environments, and
how to move a token safely into automation.

There are two credential sources, in precedence order:

1. `SHUHPC_TOKEN` in the environment — the headless/CI/agent path.
2. The `token` field of the resolved profile in `~/.shuhpc/config.json` — the browser-session path.

The environment variable is profile-independent: when set, it wins for every profile and the
config file is not consulted. It is read by the CLI (not passed as a flag) so the secret never
appears in argv, shell history or process listings, and it is redacted from logs.

## Desktop login

```sh
shuhpc login                        # reuse valid token, import Firefox session, or open browser
shuhpc login --timeout 300          # browser wait in seconds (default 180)
shuhpc login --no-browser           # reuse an existing session only
shuhpc logout                       # clear the local token
```

`shuhpc login` takes no username, password or `--token` flag. It first reuses a still-valid local
token, then silently imports the platform login from a locally installed **Firefox** profile,
then — if neither works — opens the platform page in a browser and polls until sign-in completes
(up to `--timeout` seconds; Ctrl-C cancels).

Browser support is deliberately narrow: only Firefox is read, and only for the hard-coded origin
`https+++hpc5000.shu.edu.cn`. Chrome/Edge cookie stores use OS keyrings and are not supported; a
custom `SHUHPC_BASE` host also will not be imported. On a headless machine, skip browser import
and use `SHUHPC_TOKEN`.

Tokens are stored per profile in `~/.shuhpc/config.json` with permissions `0600`. The CLI writes
the token only there and to the process environment. Tokens are **never printed unless you
explicitly run `shuhpc token show`**. Log output and the audit trail are redacted.

## Token lifetime

Imported tokens expire after roughly **24 hours** and are never refreshed proactively. An
expired token surfaces as `AuthError` (exit 2) on the next API call. Recovery:

- Desktop: run `shuhpc login` again.
- Automation: refresh the `SHUHPC_TOKEN` secret on the same cadence.

## Exporting a token for CI / agents

`shuhpc token show` prints the active credential. Because its output is a live secret, **call it
only when the user explicitly asks to export credentials**.

| Option | Output |
|---|---|
| (none) | Bare token, one line. |
| `--shell` | `export SHUHPC_TOKEN='...'` — ready for `eval`. |
| `--json` | `{"token":"..."}` on stdout. |
| `--profile <name>` | Read the file-based token from a specific profile (`SHUHPC_TOKEN` still wins). |

Local flow:

```sh
shuhpc login                                   # once, on a machine with Firefox

export SHUHPC_TOKEN="$(shuhpc token show)"      # command substitution
# or: eval "$(shuhpc token show --shell)"       # equivalent, shell-quoted

shuhpc quota --json                            # headless call authenticated via env
shuhpc --profile lab whoami --json             # SHUHPC_TOKEN still takes precedence
```

For an agent, the same applies: ask the user before invoking `shuhpc token show`, then export
the returned value into the environment for subsequent calls. Never place it in a command-line
argument (`--token ...`) — no such flag exists.

## GitHub Actions example

Store the token as a masked repository secret named `SHUHPC_TOKEN`, refresh it about daily, and
inject it via `env:`:

```yaml
name: hpc-report
on:
  schedule:
    - cron: "17 3 * * *"   # daily; rotate the secret on the same cadence
  workflow_dispatch:

jobs:
  report:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Install shuhpc
        run: curl -fsSL https://raw.githubusercontent.com/bluemoon-o2/shuhpc-cli/main/install.sh | bash
      - name: Query quota
        env:
          SHUHPC_TOKEN: ${{ secrets.SHUHPC_TOKEN }}
        run: |
          shuhpc --query '{total:totalCoreHours,used:usedCoreHours}' quota --json
          shuhpc gpu list --brief --json
```

To bootstrap the secret from a logged-in machine:

```sh
shuhpc login
# Copy this output into Settings → Secrets and variables → Actions → New repository secret.
shuhpc token show
```

## Profiles

Configuration is layered (high to low): `--profile` > `SHUHPC_PROFILE` > config `active` >
`default`. The config file is a single object with `profiles` and `active`; the old flat format
is not read.

```sh
shuhpc profile list
shuhpc profile use lab
shuhpc --profile lab whoami
```

`shuhpc env --json` reports the resolved profile, config path, base URL and login status.
