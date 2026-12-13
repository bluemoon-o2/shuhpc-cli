# shuhpc command reference (skill)

Purpose: the command and flag list an agent needs while operating Ziqiang 5000 / HPC5000. Global
options go **before** the subcommand; local options go after. Full help: `shuhpc --help`,
`shuhpc <resource> --help`, `shuhpc <resource> <verb> --help`.

## Global options

| Option | Meaning |
|---|---|
| `--version`, `-V` | Print version and exit. |
| `-o, --output <fmt>` | `json` (default), `table`, `text`, `yaml`. |
| `--no-json` | Shorthand for `--output table`. |
| `--json` | Force JSON for this invocation; many commands also accept a local `--json`. |
| `--query <JMESPath>` | Project result fields in every format, including table/dry-run/ack. |
| `--compact` / `--pretty` | Single-line vs indented JSON. |
| `--profile <name>` | Use a named profile for this command. |
| `--dry-run` | Print the resolved plan, exit 0, no side effects. |
| `--debug` | Debug diagnostics on stderr. |

Env: `SHUHPC_OUTPUT`, `SHUHPC_PROFILE`, `SHUHPC_TOKEN`, `SHUHPC_HOME`, `SHUHPC_BASE`.
Precedence: `--output` > `--no-json` > `SHUHPC_OUTPUT` > config > `json`; profile:
`--profile` > `SHUHPC_PROFILE` > config `active` > `default`; token: `SHUHPC_TOKEN` > config file.

## Identity, config and diagnostics

| Command | Options / notes |
|---|---|
| `login` | `--no-browser`, `--timeout <sec>` (default 180); Firefox session, no password/--token. |
| `logout` | Clear local token. |
| `token show` | Export credential: default bare token, `--shell` → `export SHUHPC_TOKEN='...'`, `--json` → `{"token":"..."}`, `--profile <name>` (file-based; `SHUHPC_TOKEN` still wins). **Call only when the user explicitly asks to export credentials.** |
| `whoami` | `--full` adds department/student type/email; otherwise userId/name/roles. |
| `env` | Config paths, base URL, profile, login status, helper status. `--json`. |
| `quota` | Total/used/remaining machine-hours. `--json`. |
| `usage` | `--days <n>` (clamped ≥ 7), `-i/--interactive`, `--json` (includes daily series). |
| `doctor` | Read-only health check; exits 1 if a check fails. `--json`. |
| `log` | `--lines/-n <n>`, `--audit`, `--grep <text>`, `--json`. |
| `profile list` / `profile use <name>` | List / switch profiles. |
| `config set <key> <value>` | Only `output` is supported (`json|table|text|yaml`). |
| `plugins list` | Discovered plugins. |
| `prompt` | Interactive command browser (TTY only; not an MCP tool). |
| `mcp serve` / `mcp list` | stdio server / tool catalog (`mcp list --json`). |

## GPU

| Command | Options / notes |
|---|---|
| `gpu status` | Public GPU totals; no login needed. |
| `gpu list` | `--status <state>`, `--limit <n>`, `--brief`, `--all`, `--json`. Finished containers filtered by default. |
| `gpu templates` | `--gpu-model <model>`, `--brief`. |
| `gpu create` | `-n/--name <name>`, `--gpu-model <model>`, `--template-id <id>`, `--volume <ids>`, `--wait`. Consumes quota; dry-run first. |
| `gpu show <id>` / `gpu detail <id>` | Detail incl. SSH info (aliases). |
| `gpu delete <id>` | `-y/--yes`; irreversible. |
| `gpu port add --id <id> --port <port>` / `gpu port del --id <node-port-id>` | Manage forwards; dry-run supported. |
| `ssh --id <id>` | `--port <p>` (3333), `--user <u>` (jovyan), `--start-cmd <cmd>`, `--no-start`, `--check`. Starts sshd, ensures forward, prints ssh command. |

## CPU jobs

| Command | Options / notes |
|---|---|
| `job list` | `--status <codes>` (comma-separated, e.g. `statR,statQ`), `--limit <n>`, `--json`. |
| `job cancel <id...>` | `-y/--yes`; irreversible; multiple ids. |
| `job suspend <id...>` | `-y/--yes`; multiple ids. |
| `job resume <id>` | Resume a suspended job. |

All job writes support `--dry-run`. Status codes: `statR` running · `statQ` queued · `statH`
held · `statS` suspended · `statE` ended · `statC` completed · `statT` transferring · `statW`
waiting · `change` changing.

## Volumes and files

| Command | Options / notes |
|---|---|
| `volume list` | `--json`. |
| `volume mount <mountpoint>` | `-v/--volume <id>` required, `--debug`; read-only FUSE mount, foreground. |
| `volume umount <mountpoint>` | `--json`; needs `fusermount` (install `fuse3`). |
| `file list` (alias `ls`) | `--volume/-v <id>` **or** `--id <id>`, `--path <dir>` (default `/`), `--json`. |
| `file upload` | `--volume/-v` or `--id`, `-l/--local <file>`, `--path <dir>` (target directory). |
| `file download` | `--volume/-v` or `--id`, `-r/--remote <file>`, `-l/--local <path>`. |

Supply exactly one of `--volume` or `--id`. `--path` is a **directory**, not a full file path.

## Container exec

`exec --id <id> [--command/-c <cmd>] [--timeout <sec>] [--pod <name>] [--container <name>]
[--json] [--with-command]`

- With `--command`: non-interactive; result `{"ok":...,"exit_code":...,"stdout":...,"stderr":...}`;
  propagates the remote exit code. `--json` requires `--command`. Default timeout 10 s.
- Without `--command`: interactive terminal (TTY only; takes over the terminal).

## Output and exit codes (reminder)

stdout = result, stderr = diagnostics. Errors are JSON envelopes:
`{"ok":false,"error":{"type":"AuthError","message":"...","exit_code":2}}`. Codes: 0 success, 1
general/API, 2 auth, 3 login failed, 4 not found, 5 config, 6 unused/reserved, 7 refusal, 8
cancel, 64 usage. `doctor` → 1 on failed check; `exec --command` → remote exit code.

Full docs: [commands.md](https://github.com/bluemoon-o2/shuhpc-cli/blob/main/docs/commands.md),
[output-contract.md](https://github.com/bluemoon-o2/shuhpc-cli/blob/main/docs/output-contract.md).
