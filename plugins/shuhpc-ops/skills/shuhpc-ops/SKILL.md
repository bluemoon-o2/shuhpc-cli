---
name: shuhpc-ops
description: >-
  Operate the Shanghai University HPC5000 / Ziqiang 5000 (自强5000) supercomputing platform
  through the `shuhpc` CLI (project shuhpc-cli): query GPU containers, CPU jobs, quotas and
  data volumes; run commands inside containers; transfer files; manage SSH/port forwards and
  profiles. Use when the user asks about HPC5000/Ziqiang 5000 GPU containers, CPU jobs,
  quotas, volumes, files, SSH, or running commands on the platform — including `shuhpc`,
  `shuhpc-cli`, `shu-ai`, GPU-hour/billing questions, quota checks, data transfers, mount
  cleanup, or auth failures — even if they do not name the tool. Not for general SSH/host
  administration, Kubernetes management, or writing a new platform API client.
---

# shuhpc Operations

`shuhpc` is the command-line client for the Shanghai University **Ziqiang 5000 / HPC5000
(自强5000)** platform. It wraps GPU containers, CPU jobs, quotas, data volumes and the container
terminal behind one consistent `resource → verb` command tree. Commands return JSON by default;
progress and errors go to stderr. See [commands reference](references/commands.md) for every
command and flag, and [workflows](references/workflows.md) for end-to-end recipes.

## Install and verify

```sh
npx skills add bluemoon-o2/shuhpc-cli                       # install/update this skill; restart the agent
curl -fsSL https://raw.githubusercontent.com/bluemoon-o2/shuhpc-cli/main/install.sh | bash
shuhpc --version && shuhpc doctor                           # verify CLI + environment
```

The skill documents commands; it does not install the CLI. Python 3.10+ is needed only for a
source install. On Linux the native helper builds on first use of `exec`/`volume mount` (Cargo
required); the release wheel and standalone binary bundle it.

## Conventions — read before running anything

- **Global options go before the subcommand**: `--output json|table|text|yaml`, `--query
  '<JMESPath>'`, `--compact/--pretty`, `--json/--no-json`, `--profile <name>`, `--dry-run`,
  `--debug`. JSON is the default regardless of TTY; use `--output table` for humans.
- **stdout = result, stderr = diagnostics.** `--query` projects fields in every format (including
  table and dry-run/ack results). Prefer `--query` over piping a large table to `jq`.
- **Confirm intent before `--yes` on destructive operations.** `gpu delete`, `job cancel`,
  `job suspend`, `volume umount` and overwriting uploads need `-y/--yes` in non-interactive
  shells; without it the command is refused (exit 7). Never add `--yes` on the user's behalf
  without confirming they really want the action.
- **Preview with `--dry-run`** (global). It resolves the plan, prints JSON and changes nothing:
  ```json
  {"dry_run":true,"action":"gpu.delete","target":"48075"}
  ```
- **Pin auto-selected resources for repeatable runs.** `gpu create` picks the first enabled
  template and an available volume; those choices can change, so use `--template-id` and
  `--volume` in automation and re-check `gpu list --json` before retrying writes.
- **Prefer `exec --command` with a bounded `--timeout`** over the interactive terminal; it is
  non-interactive and returns `exit_code`/`stdout`/`stderr`.
- **`--wait` works in every format** (JSON and MCP too) and returns the resolved container id.
- **Run `shuhpc doctor` first** when the environment looks wrong (read-only).
- **MCP tools:** `shuhpc mcp serve` exposes the CLI over stdio; `shuhpc mcp list --json` is the
  live tool catalog. See the [MCP tool catalog](https://github.com/bluemoon-o2/shuhpc-cli/blob/main/docs/mcp.md).
  `volume mount`, `prompt` and `mcp serve` are intentionally not tools.

## Authentication

- Desktop: `shuhpc login` reuses a token, imports a **Firefox** browser session, or opens the
  browser and waits (`--timeout`, default 180 s). `--no-browser` reuses only. No password or
  `--token` flag exists. Tokens live in `~/.shuhpc/config.json` with mode `0600` and expire in
  ~24 h; on exit 2, log in again.
- Headless/CI/agents: export `SHUHPC_TOKEN`; it is read by the CLI and takes precedence over the
  config file. Tokens are redacted from logs and never printed **unless you explicitly run
  `shuhpc token show`**.
- **`shuhpc token show`** prints the active token (default bare, `--shell` prints an
  `export SHUHPC_TOKEN='...'` line, `--json` prints `{"token":"..."}`, `--profile` selects a
  profile). **Call it ONLY when the user explicitly asks to export credentials** — its output is
  a live secret. Otherwise have them set `SHUHPC_TOKEN` as a CI secret.
- Never put a credential in argv, shell history or a script literal. See the
  [authentication guide](https://github.com/bluemoon-o2/shuhpc-cli/blob/main/docs/authentication.md).

## Error envelope and exit codes

Every failure writes one JSON object to stderr (nothing on stdout):

```json
{"ok":false,"error":{"type":"AuthError","message":"Not logged in. Please run shuhpc login first","exit_code":2}}
```

`error.type`, `error.exit_code` and an optional `error.status_code` (platform HTTP status) are
always present. Usage errors (64), confirmation refusal (7) and cancellation (8) are envelopes too.

| Code | Meaning | Code | Meaning |
|---:|---|---:|---|
| 0 | Success | 5 | Configuration error |
| 1 | General / API error | 6 | Unused / reserved |
| 2 | Not logged in / expired | 7 | Destructive op refused without `--yes` |
| 3 | Login failed | 8 | Cancelled by the user |
| 4 | Resource not found | 64 | Usage error |

`error.type` ∈ `ShuhpcError`, `AuthError`, `LoginError`, `NotFoundError`, `APIError`,
`ConfigError`, `ConfirmationRefusedError`, `UserCancelledError`, `UsageError`. `doctor` exits 1 if
a check fails; `exec --command` returns the remote command's exit code. Full contract:
[output and exit contract](https://github.com/bluemoon-o2/shuhpc-cli/blob/main/docs/output-contract.md).

## Common commands

```sh
shuhpc gpu status                            # public GPU availability, no login
shuhpc --query '[].{id:id,status:status}' gpu list --json
shuhpc quota --json ; shuhpc whoami --json
shuhpc job list --status statR,statQ --json
shuhpc volume list --json
shuhpc file list -v <volume-id> --path /datasets --json   # or --id <container-id>
shuhpc exec --id <id> --command 'nvidia-smi -L' --timeout 30 --json
```

`file` commands target either `-v/--volume <volume-id>` **or** `--id <container-id>`; `--path` is
a target directory, not a file path. Job status codes: `statR` running, `statQ` queued, `statH`
held, `statS` suspended, `statE` ended, `statC` completed, `statT` transferring, `statW` waiting,
`change` changing.

## Routing

| Need | Read |
|---|---|
| Exact command/flag, global options, profiles | [references/commands.md](references/commands.md) |
| Create/transfer/job/CI recipes | [references/workflows.md](references/workflows.md) |
| Quota, GPU hours, pricing, "how long can it run" | [billing.md](https://github.com/bluemoon-o2/shuhpc-cli/blob/main/docs/billing.md) |
| MCP tools and safety hints | [mcp.md](https://github.com/bluemoon-o2/shuhpc-cli/blob/main/docs/mcp.md) |
| Errors, hangs, mounts, auth failures | [troubleshooting.md](https://github.com/bluemoon-o2/shuhpc-cli/blob/main/docs/troubleshooting.md) |
| Platform API quirks | [platform-notes.md](https://github.com/bluemoon-o2/shuhpc-cli/blob/main/docs/platform-notes.md) |

Full project docs: [README](https://github.com/bluemoon-o2/shuhpc-cli#readme) ·
[llms.txt](https://github.com/bluemoon-o2/shuhpc-cli/blob/main/llms.txt).
