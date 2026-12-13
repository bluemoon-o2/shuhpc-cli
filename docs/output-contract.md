# Output and exit contract

Purpose: the stable contract that scripts and agents can rely on. It applies to the CLI and to
every MCP tool, because each tool is a normal CLI invocation under the hood.

## Streams and formats

- **stdout** carries only the command result — one parseable payload (JSON by default).
- **stderr** carries progress, hints, warnings and **all errors**, including usage errors.
- The default format is **JSON regardless of TTY**. Human-readable output is opt-in.

| Option / variable | Effect |
|---|---|
| `-o, --output json|table|text|yaml` | Select a format; `json` is the default. |
| `--no-json` | Shorthand for `--output table`. |
| `--json` | Force JSON for this invocation; many commands also accept a local `--json`. |
| `--query '<JMESPath>'` | Project fields in **every** format — JSON, YAML, `table`, and dry-run/ack results. |
| `--compact` / `--pretty` | Single-line vs indented JSON; compact when redirected, pretty on a TTY by default. |
| `SHUHPC_OUTPUT` | Default format when no flag is given. |
| `shuhpc config set output <fmt>` | Persist a default format. |

Format precedence: `--output` > `--no-json` > `SHUHPC_OUTPUT` > config `output` > `json`.

`--brief` (on `gpu list` / `gpu templates`) prints one compact row per line and respects
`--output`: its rows become plain objects in JSON mode rather than always being raw text.

A scalar `--query` projection (e.g. `--query id`) is printed plainly in `table` mode because it
has no table structure. An invalid expression raises `ConfigError` (exit 5).

Examples:

```sh
shuhpc --query '[].{id:id,status:status}' gpu list
shuhpc --output table whoami
SHUHPC_OUTPUT=table shuhpc quota
shuhpc --compact --json gpu status
```

## Error envelope

Every failure — business errors, usage errors (exit 64), confirmation refusal (7) and
cancellation (8) — emits one compact JSON object on stderr. Nothing is written to stdout on a
failed invocation except output already produced before the error.

```json
{"ok":false,"error":{"type":"AuthError","message":"Not logged in. Please run shuhpc login first","exit_code":2}}
```

An API failure carries the platform HTTP status as an optional field:

```json
{"ok":false,"error":{"type":"APIError","message":"request failed (HTTP 403)","exit_code":1,"status_code":403}}
```

Fields:

- `ok` — always `false`.
- `error.type` — the exception class name (see enum below).
- `error.message` — human-readable description, redacted of credentials.
- `error.exit_code` — the process exit code (same as the shell status).
- `error.status_code` — present only for `APIError` when the platform returned an HTTP status.

In `--output yaml` mode the same envelope is serialised as YAML. In `table`/`text` mode errors
remain plain rich text with a hint, since a structured envelope is only meaningful in machine
mode. Usage errors are emitted as JSON even before global options are parsed.

`error.type` values: `ShuhpcError`, `AuthError`, `LoginError`, `NotFoundError`, `APIError`,
`ConfigError`, `ConfirmationRefusedError`, `UserCancelledError`, `UsageError`. Unexpected Python
exceptions report their own class name with exit code 1.

## Exit codes

| Code | Meaning | Retry? |
|---:|---|---|
| 0 | Success | — |
| 1 | General or platform API error | Read-only calls: yes, with backoff |
| 2 | Not logged in / token expired | Refresh token, then retry |
| 3 | Login failed | Fix browser session; do not loop |
| 4 | Resource not found | Check ids; no blind retry |
| 5 | Configuration error | Fix config / `--query` expression |
| 6 | **Unused / reserved** — never emitted | — |
| 7 | Destructive operation refused without `--yes` (non-interactive) | Confirm intent first |
| 8 | Cancelled by the user | No |
| 64 | Usage error (unknown option, missing argument) | Fix the invocation |

Two special cases:

- `shuhpc doctor` returns 1 if any check failed, 0 otherwise.
- `shuhpc exec --command` returns the **remote command's** exit code (`result.exit_code`), so a
  non-zero status may reflect the command, not the CLI. Inspect the JSON envelope's `exit_code`
  and `stdout`/`stderr` to tell them apart.

Ctrl-C during an interactive `login` exits 130.

## Dry-run and acknowledgement shapes

`--dry-run` prints the resolved plan and exits 0 without contacting the platform:

```json
{"dry_run":true,"action":"gpu.create","target":"train","gpu_model":"A100","template_id":12,"volumes":[3]}
```

In human mode it prints `dry-run (not executed): ...` to stdout. Completion acknowledgements
(`logout`, `job cancel`, `file upload`, `config set`, etc.) emit a small structured object with
`ok: true` plus action-specific fields in machine mode, and a one-line message in human mode.

## Audit records

Operations write to `~/.shuhpc/logs/audit.jsonl` (JSON Lines, append-only) **after** they
complete, with `status: "ok"` or `status: "error"` and an optional `error` field. Tokens and
secrets are redacted before they reach disk or logs. Inspect with `shuhpc log --audit --json`.

## MCP behavior

An MCP tool call returns a text block (stdout, with stderr appended on failure) and, when the
SDK supports it, a `structuredContent` block parsed from the JSON output. Failures set
`isError: true` and preserve the error envelope. See [mcp.md](mcp.md).
