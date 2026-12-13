# Command reference

Purpose: the complete `shuhpc` command and flag reference. This page is derived from
`shuhpc --help`, the per-command help pages, and the tool table in `src/shuhpc/mcp.py`. When in
doubt, the installed CLI is authoritative: `shuhpc <command> --help`.

`shuhpc` targets the Shanghai University HPC5000 / Ziqiang 5000 (自强5000) platform. Commands use a
`resource → verb` hierarchy and reuse the same verbs across resources.

## Global options

Global options go **before** the subcommand:

```sh
shuhpc --output table --query '[].{id:id,status:status}' gpu list
```

| Option | Meaning |
|---|---|
| `--version`, `-V` | Print the version and exit. |
| `-o, --output <fmt>` | `json` (default), `table`, `text` or `yaml`. |
| `--no-json` | Shorthand for `--output table`. |
| `--json` | Force JSON for this invocation (the normal default anyway). |
| `--query <JMESPath>` | Project result fields; applies in every format, including `table`, dry-run and ack results. |
| `--compact` / `--pretty` | Single-line vs indented JSON. Single-line when redirected, indented on a TTY by default. |
| `--profile <name>` | Use a named profile for this command. |
| `--dry-run` | Print the resolved plan and exit 0 without side effects; accepts `--json`. |
| `--debug` | Write debug diagnostics to stderr. |

Relevant environment variables: `SHUHPC_OUTPUT` (default format), `SHUHPC_PROFILE` (default
profile), `SHUHPC_TOKEN` (headless/CI credential), `SHUHPC_HOME` (state directory, default
`~/.shuhpc`), `SHUHPC_BASE` (platform base URL). `SHUHPC_INSTALL_DIR` is used only by
`install.sh`.

Precedence: `--output` > `--no-json` > `SHUHPC_OUTPUT` > config `output` > `json`. Profile:
`--profile` > `SHUHPC_PROFILE` > config `active` > `default`. Token: `SHUHPC_TOKEN` > resolved
profile's config file.

Most commands also accept a command-local `--json`, which overrides the global `--output` for
that command. See [output-contract.md](output-contract.md).

## Top-level commands

### `shuhpc login`

Reuse a valid local token, import a Firefox browser session, or open the browser and wait for
sign-in. No username/password or `--token` flag.

| Option | Meaning |
|---|---|
| `--no-browser` | Reuse an existing browser session only; do not open a browser (headless). |
| `--timeout <seconds>` | Browser-login wait, default 180. |

### `shuhpc logout`

Clear the local token. Combine with the global `--dry-run` to preview.

### `shuhpc token show`

Print the active credential so it can be exported into a CI/agent environment. **Only run this
when the user explicitly asks to export credentials**: its output is a live credential.

| Option | Meaning |
|---|---|
| `--shell` | Print `export SHUHPC_TOKEN='...'` ready to `eval`. |
| `--json` | Print `{"token":"..."}` on stdout. |
| `--profile <name>` | Read the file-based token from a specific profile (`SHUHPC_TOKEN` still takes precedence). |

Default output is the bare token with no trailing decoration. This is the only command that prints
a token; it does not log or audit the value, and `--query`/output flags cannot mangle it. The value
expires in roughly 24 hours and must be refreshed by logging in again.

### `shuhpc whoami`

Show identity. Default fields: `userId`, `name`, `roles`.

| Option | Meaning |
|---|---|
| `--full` | Include department, student type and email. |
| `--json` | Command-local JSON override. |

### `shuhpc env`

Show config paths, profiles, base URL, login status and bundled-helper status. `--json` supported.

### `shuhpc quota`

Show machine-hour quota (total, used, remaining). `--json` supported.

### `shuhpc usage`

Quota and consumption analysis. In a terminal, `-i` enters the interactive view (Overview /
Hardcore tabs); otherwise static output is printed. `--json` includes the daily series.

| Option | Meaning |
|---|---|
| `--days <n>` | Days in the report; clamped to at least 7 (default 30). |
| `-i, --interactive` / `--no-interactive` | Force or suppress the interactive view. |
| `--json` | Machine-readable report including the daily series. |

Daily values are estimates derived from cumulative consumption; the platform has no per-day
data. See [billing.md](billing.md).

### `shuhpc doctor`

Read-only health check: CLI version, FUSE tools, native helper, login, credential exposure and
config permissions. Returns exit 1 if any check fails. `--json` supported.

### `shuhpc log`

Show persistent logs (`shuhpc.log`) or the append-only audit trail (`audit.jsonl`).

| Option | Meaning |
|---|---|
| `-n, --lines <n>` | Trailing lines to show (default 20). |
| `--audit` | Read the audit trail instead of the run log. |
| `--grep <text>` | Keep only matching lines. |
| `--json` | Emit `{"path":...,"lines":[...]}`. |

### `shuhpc exec`

Run a command in a container terminal. Without `--command` it takes over the terminal
(interactive, TTY only); with `--command` it is non-interactive and returns
`{"ok":...,"exit_code":...,"stdout":...,"stderr":...}`, propagating the remote exit code.

| Option | Meaning |
|---|---|
| `--id <id>` | Container id (required). |
| `-c, --command <cmd>` | Non-interactive command to run once. |
| `--timeout <seconds>` | Wait for output, default 10. |
| `--pod <name>` | Select a Pod when several exist. |
| `--container <name>` | Select a container when several exist. |
| `--json` | Require `--command`; JSON result. |
| `--with-command` | Echo command and container id in the result. |

### `shuhpc prompt`

Interactive command browser: lists commands, asks for arguments, runs the assembled command.
Requires a TTY; refused in non-interactive shells. Not exposed as an MCP tool.

### `shuhpc profile list` / `shuhpc profile use <name>`

List profiles and the active one; switch the default profile.

### `shuhpc config set <key> <value>`

Set a local config value. Currently only `output` is supported, with values
`json|table|text|yaml`.

### `shuhpc plugins list`

List discovered/loaded plugins (entry-point based).

### MCP commands

```sh
shuhpc mcp serve             # stdio server for MCP clients
shuhpc mcp list --json       # tool catalog with JSON Schemas and annotations
```

See [mcp.md](mcp.md).

## GPU commands

### `shuhpc gpu status`

Platform-wide GPU totals (public endpoint, no login). JSON example:

```json
[{"gpuModel":"A100","total":80,"allocated":64,"free":16}]
```

### `shuhpc gpu list`

List my containers; destroyed (`Succeeded`) containers are excluded by default.

| Option | Meaning |
|---|---|
| `--status <state>` | Filter by status, e.g. `Running`, `Succeeded`. |
| `--limit <n>` | Maximum entries (default 100, capped at 100). |
| `--brief` | Compact one-line rows: `id`, `status`, `name`, `pods`. |
| `--all` | Include destroyed containers. |
| `--json` | Command-local JSON override. |

### `shuhpc gpu templates`

List available templates.

| Option | Meaning |
|---|---|
| `--gpu-model <model>` | Filter by model, e.g. `A100` / `4090`. |
| `--brief` | Keep key fields only. |

### `shuhpc gpu create`

Create a container from a template; consumes quota and incurs charges.

| Option | Meaning |
|---|---|
| `-n, --name <name>` | Container name (required). |
| `--gpu-model <model>` | GPU model (required). |
| `--template-id <id>` | Pin a template instead of auto-selecting the first enabled one. |
| `--volume <ids>` | Comma-separated volume ids; auto-selected if omitted. |
| `--wait` | Block until the container is `Running`; the result includes the resolved id. |

Use the global `--dry-run` to preview the resolved plan.

### `shuhpc gpu show <id>` / `shuhpc gpu detail <id>`

Show container details, including SSH information. Both spellings are aliases.

### `shuhpc gpu delete <id>`

Destroy a container (irreversible). `-y, --yes` skips confirmation (required in scripts).

### `shuhpc gpu port add --id <id> --port <port>`

Create a port forward. `shuhpc gpu port del --id <node-port-id>` deletes one. Both support the
global `--dry-run`.

### `shuhpc ssh --id <id>`

Start `sshd` in the container and ensure port forwarding; prints a copyable `ssh` command.

| Option | Meaning |
|---|---|
| `--id <id>` | Container id (required). |
| `--port <port>` | Inside port for `sshd`, default 3333. |
| `--user <user>` | Login user, default `jovyan`. |
| `--start-cmd <cmd>` | Command that starts `sshd`, default `ccgo start`. |
| `--no-start` | Skip starting `sshd`. |
| `--check` | Only perform a connectivity check. |

## CPU job commands

| Command | Arguments / options |
|---|---|
| `shuhpc job list` | `--status <states>` (comma-separated, e.g. `statR,statQ`), `--limit <n>`, `--json` |
| `shuhpc job cancel <id...>` | `-y, --yes`; multiple ids; irreversible |
| `shuhpc job suspend <id...>` | `-y, --yes`; multiple ids |
| `shuhpc job resume <id>` | resumes a suspended job |

All job writes support the global `--dry-run`. Status codes are listed in
[troubleshooting.md](troubleshooting.md).

## Volume commands

| Command | Arguments / options |
|---|---|
| `shuhpc volume list` | `--json` |
| `shuhpc volume mount <mountpoint>` | `-v, --volume <id>` (required), `--debug`; read-only FUSE mount, foreground-blocking |
| `shuhpc volume umount <mountpoint>` | `--json`; needs `fusermount`/`fuse3` |

`volume mount` builds the native helper on first use and is intentionally not an MCP tool.

## File commands

`file` operations target **either** a volume (`-v/--volume <volume-id>`) **or** a container
(`--id <container-id>`). Supply exactly one.

| Command | Arguments / options |
|---|---|
| `shuhpc file list` (alias `ls`) | `--volume/-v <id>` or `--id <id>`, `--path <dir>` (default `/`), `--json` |
| `shuhpc file upload` | `--volume/-v` or `--id`, `-l/--local <file>` (required), `--path <dir>` (target directory) |
| `shuhpc file download` | `--volume/-v` or `--id`, `-r/--remote <file>` (required), `-l/--local <path>` (defaults to filename) |

`--path` is a **directory**, not a full file path. Uploads/downloads support the global
`--dry-run`. See [platform-notes.md](platform-notes.md) for platform transfer quirks.
