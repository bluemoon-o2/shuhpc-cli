# Automation and CI

Purpose: safe, repeatable patterns for driving `shuhpc` from scripts, CI and agents. The CLI is
JSON-first and non-interactive by default, so it is designed for unattended use.

## Core rules

1. **Preview before you commit.** `--dry-run` is global (before the subcommand), resolves the
   plan and exits 0 without calling the platform:
   ```sh
   shuhpc --dry-run --json gpu create --name train --gpu-model A100
   # {"dry_run":true,"action":"gpu.create","target":"train","gpu_model":"A100",...}
   ```
2. **Confirm consciously.** Destructive commands refuse with exit 7 in non-interactive shells.
   Add `--yes` only after checking the dry-run and confirming user intent. In an interactive TTY
   a declined prompt exits 8. Both are structured errors on stderr.
3. **Wait for readiness.** `--wait` works in every output format, including JSON and MCP. The
   result includes the resolved container id when it reaches `Running`.
4. **Bound every wait.** Subprocess calls have hard timeouts. Tune `exec --timeout` (default 10 s)
   and `login --timeout` (default 180 s). Never rely on an unbounded foreground command.

## Non-interactive examples

```sh
# Query with a projection; no login? use gpu status (public)
shuhpc --query '[].{id:id,status:status}' gpu list --json

# Create, wait for readiness, capture the id
id=$(shuhpc gpu create --name train --gpu-model A100 --wait --json | jq -r '.id')

# Run a bounded command; the remote exit code is propagated
shuhpc exec --id "$id" --command 'nvidia-smi -L' --timeout 30 --json

# Preview then destroy
shuhpc --dry-run --json gpu delete "$id"
shuhpc gpu delete "$id" --yes --json

# Job and file operations
shuhpc job cancel 12345 12346 --yes --json
shuhpc file upload -v 7 -l ./data.csv --path /datasets --json
```

In a script, always capture stderr separately and branch on the exit code:

```sh
set +e
shuhpc gpu delete "$id" --yes 2>err.json
code=$?
set -e
case "$code" in
  0)   echo "deleted" ;;
  7|8) jq -r '.error.message' err.json ;;   # refusal/cancel: ask the user
  64)  jq -r '.error.message' err.json ;;   # fix arguments
  *)   jq -r '.error | "\(.type) \(.exit_code): \(.message)"' err.json; exit "$code" ;;
esac
```

See [output-contract.md](output-contract.md) for the full code table and envelope shape.

## Idempotency and retries

`gpu create` auto-selects the first enabled template and available volumes. **Those choices can
change between runs**, so a retried create is not guaranteed to be identical and can produce a
duplicate container. For repeatable automation:

- Pin `--template-id` and `--volume` (comma-separated ids).
- Re-check state with `shuhpc --query '[].{id:id,name:name,status:status}' gpu list --json`
  before retrying any write.
- Treat dry-run output as the resolved plan, not as a reservation.

Retry guidance by exit code:

| Code | Action |
|---:|---|
| 0 | Done. |
| 1 | Read-only calls: retry with exponential backoff; writes: check state first. |
| 2 | Refresh the token (`shuhpc login` or a new `SHUHPC_TOKEN`); then retry. |
| 3 | Fix the browser/credentials; do not loop. |
| 4 | Verify the id; do not retry blindly. |
| 5 | Fix config or `--query`. |
| 7 / 8 | Confirm intent with the user; do not auto-confirm. |
| 64 | Fix the invocation; arguments are invalid. |

## Headless authentication

Browser import is Firefox-only and needs a desktop session. In CI, set `SHUHPC_TOKEN` as a masked
secret — it is read by the CLI and overrides the config file. Obtain it on a logged-in machine
with `shuhpc token show` **only when the user explicitly asks to export credentials**, then store
it as a secret. Tokens expire in ~24 h and must be rotated on that cadence. Full examples,
including GitHub Actions, are in [authentication.md](authentication.md).

## Audit trail

Operations write an append-only JSON Lines record to `~/.shuhpc/logs/audit.jsonl` **after**
completion, with `status: "ok"` or `status: "error"` and an optional `error` field. Inspect it:

```sh
shuhpc log --audit --json
shuhpc log --audit --grep gpu.delete --lines 50
```

Credentials are redacted before anything is written to disk or logs.
