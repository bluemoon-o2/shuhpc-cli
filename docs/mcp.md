# MCP tool catalog

Purpose: describe the stdio MCP server, its tools, shared parameters and safety hints, so an
agent can choose the right tool without guessing. The catalog grows with the CLI — always treat
`shuhpc mcp list --json` as the single source of truth for names, JSON Schemas and annotations.

## Running the server

```sh
shuhpc mcp serve             # stdio transport; protocol on stdout, logs on stderr
shuhpc mcp list --json       # live catalog with inputSchema + annotations
```

Client configuration:

```json
{
  "mcpServers": {
    "shuhpc": { "command": "shuhpc", "args": ["mcp", "serve"] }
  }
}
```

Every tool ultimately runs the corresponding CLI command through the same in-process path, so
`--dry-run`, profiles, output formats, error envelopes and exit codes behave as on the command
line. Concurrent calls are serialised because the invocation shares process state.

## Shared parameters

Every tool accepts these global parameters in addition to its own arguments:

| Parameter | Mapping | Meaning |
|---|---|---|
| `query` | `--query` | JMESPath projection applied to the result. |
| `output` | `--output` | `json` (default), `table`, `text`, `yaml`. |
| `profile` | `--profile` | Named profile to use. |
| `compact` | `--compact` / `--pretty` | `true` → single-line JSON, `false` → indented; omit to keep the default. |

Absent values change nothing. Each tool advertises MCP annotations — `readOnlyHint`,
`destructiveHint`, `idempotentHint` — based on the CLI command it invokes. Successful calls return
a text block plus `structuredContent` (the parsed JSON result) when the installed MCP SDK
supports it; failures set `isError: true` and preserve the stderr error envelope.

## Tools

Safety hints: **RO** = read-only · **W** = state-changing, not destructive · **ID** = idempotent
state change · **D** = destructive/irreversible or arbitrary code. Confirm user intent before
calling a **D** tool with `yes: true`.

### Identity, environment and diagnostics

| Tool | Purpose | Key parameters | Hint |
|---|---|---|---|
| `whoami` | Current user identity (userId/name/roles) | — | RO |
| `env` | Login status, config paths, helper status | — | RO |
| `login` | Log in from credentials/browser | `no_browser`, `timeout` | ID |
| `logout` | Clear local login state | — | D |
| `quota` | GPU quota | — | RO |
| `doctor` | One-shot health check | — | RO |
| `log` | Run log / audit trail | `lines`, `audit`, `grep` | RO |
| `usage` | Quota and consumption analysis | `days` (clamped ≥ 7) | RO |
| `profile_list` | List profiles and active one | — | RO |
| `profile_use` | Switch default profile | `name` | ID |
| `config_set` | Set a local config value | `key` (`output`), `value` | ID |
| `plugins_list` | List discovered plugins | — | RO |

`login` **is** exposed, but a browser login may block for up to `timeout` seconds; on a headless
machine pass `no_browser: true`. Use `SHUHPC_TOKEN` for unattended authentication.

### GPU containers

| Tool | Purpose | Key parameters | Hint |
|---|---|---|---|
| `gpu_status` | Platform GPU totals (public, no login) | — | RO |
| `gpu_list` | My containers (finished ones filtered out) | `status`, `limit`, `brief`, `all_containers` | RO |
| `gpu_templates` | Available templates | `gpu_model`, `brief` | RO |
| `gpu_detail` | Container detail incl. SSH info | `notebook_id` | RO |
| `gpu_show` | Alias of `gpu_detail` | `notebook_id` | RO |
| `gpu_create` | Create a container (consumes quota) | `name`, `gpu_model`, `template_id`, `volume_ids`, `wait`, `dry_run` | W |
| `gpu_delete` | Destroy a container (irreversible) | `notebook_id`, `yes`, `dry_run` | D |
| `gpu_port_add` | Create a port forward | `notebook_id`, `port`, `dry_run` | W |
| `gpu_port_del` | Delete a port forward | `node_port_id`, `dry_run` | D |

Prefer `gpu_create` with `dry_run: true` first; then pin `template_id`/`volume_ids` for repeatable
runs. Never call `gpu_delete` with `yes: true` unless the user explicitly confirmed it.

### CPU jobs

| Tool | Purpose | Key parameters | Hint |
|---|---|---|---|
| `job_list` | List CPU jobs | `status` (comma-separated), `limit` | RO |
| `job_cancel` | Cancel jobs (irreversible) | `job_ids`, `yes`, `dry_run` | D |
| `job_suspend` | Suspend jobs | `job_ids`, `yes`, `dry_run` | D |
| `job_resume` | Resume a job | `job_id`, `dry_run` | ID |

### Volumes and files

| Tool | Purpose | Key parameters | Hint |
|---|---|---|---|
| `volume_list` | List data volumes | — | RO |
| `volume_umount` | Unmount a local volume mount | `mountpoint`, `dry_run` | D |
| `file_ls` | List files on a volume or container | `volume_id` **or** `notebook_id`, `path` | RO |
| `file_upload` | Upload a local file | `volume_id` or `notebook_id`, `local`, `path`, `dry_run` | D |
| `file_download` | Download a remote file | `volume_id` or `notebook_id`, `remote`, `local`, `dry_run` | W |

`file_*` tools map `volume_id` → `--volume` and `notebook_id` → `--id`; supply exactly one.
`path` is a target **directory**.

### Container access

| Tool | Purpose | Key parameters | Hint |
|---|---|---|---|
| `exec_command` | Run one command in a container | `notebook_id`, `command`, `timeout`, `pod`, `container`, `with_command` | D |
| `ssh_prepare` | Start `sshd` + ensure port forward | `notebook_id`, `port`, `user`, `no_start`, `check_only`, `dry_run` | ID |

`exec_command` is marked destructive because the command can modify the container. Restrict it to
read-only commands unless the user asks otherwise.

## Tools deliberately not exposed

- `volume mount` — a foreground FUSE mount that blocks until unmounted; would hang the server.
- `prompt` — requires an interactive terminal; agents cannot answer its prompts.
- `mcp serve` — recursive: it would start a server inside the server.

Use `volume_list` / `file_*` for data access instead of mounting, and explicit tools instead of
`prompt` (or inspect `shuhpc mcp list --json` for that purpose).
