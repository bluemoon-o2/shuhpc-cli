<div align="center">
  <img src="assets/shuhpc-cli-logo.png" alt="shuhpc-cli" width="760">
</div>

<p align="center">
  <a href="https://github.com/bluemoon-o2/shuhpc-cli/actions/workflows/ci.yml"><img src="https://github.com/bluemoon-o2/shuhpc-cli/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/bluemoon-o2/shuhpc-cli/releases/latest"><img src="https://img.shields.io/github/v/release/bluemoon-o2/shuhpc-cli?label=release" alt="Release"></a>
  <a href="https://github.com/bluemoon-o2/shuhpc-cli/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-blue" alt="Python 3.10+">
</p>

<p align="center">
  Command-line client for the Shanghai University <b>HPC5000</b> / <b>Ziqiang 5000 (自强5000)</b> supercomputing platform.<br>
  Discover resources, run containers and jobs, move data, and automate everything with structured output.
</p>

One command tree for GPU containers, CPU jobs, quotas, volumes and files — built for humans **and**
AI agents, with JSON on stdout, documented exit codes, a stdio MCP server and a published skill.

## Quick start

```sh
curl -fsSL https://raw.githubusercontent.com/bluemoon-o2/shuhpc-cli/main/install.sh | bash
shuhpc login
shuhpc gpu status
shuhpc --output table quota
shuhpc doctor                       # check the environment at any time
```

## For AI agents

Three supported paths, all backed by the same CLI code and contract: the **agent skill**
(instructions), the **MCP server** (~31 tools over stdio), and the **plain CLI** (JSON-first,
`--query`, structured errors). Install or update the skill:

```sh
npx skills add bluemoon-o2/shuhpc-cli
```

Restart the agent, then paste a first prompt:

> Use the `shuhpc-ops` skill and shuhpc MCP tools to check my Ziqiang 5000 (HPC5000) GPU quota
> and list running GPU containers. Show only `id`, `name`, `status` as JSON. Do not create or
> delete anything.

MCP client config — Claude Code (`.mcp.json` or `claude mcp add shuhpc -- shuhpc mcp serve`)
and Cursor (`~/.cursor/mcp.json`) use the same JSON:

```json
{
  "mcpServers": {
    "shuhpc": { "command": "shuhpc", "args": ["mcp", "serve"] }
  }
}
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.shuhpc]
command = "shuhpc"
args = ["mcp", "serve"]
```

Read the [MCP tool catalog](docs/mcp.md) for tools, safety hints and shared `query`/`output`/
`profile`/`compact` parameters. The tool count changes — use `shuhpc mcp list --json` as the
single source of truth. Follow the [output/exit contract](#output-and-exit-codes) (also in
[docs/output-contract.md](docs/output-contract.md)): stdout = result, stderr = diagnostics.

**Headless caveat:** browser login needs a desktop Firefox session. In CI/headless environments
log in once locally, obtain the credential with `shuhpc token show`, and export `SHUHPC_TOKEN`
(see [Authentication](#authentication)); never put credentials in argv.

## Install, update, uninstall

The [releases page](https://github.com/bluemoon-o2/shuhpc-cli/releases/latest) hosts the Linux
x86_64 standalone binary; the installer verifies it before replacing an existing install.
**Update** by re-running the installer:

```sh
curl -fsSL https://raw.githubusercontent.com/bluemoon-o2/shuhpc-cli/main/install.sh | bash
shuhpc --version && shuhpc doctor   # verify install or update
```

The default destination is `~/.local/bin/shuhpc` (`SHUHPC_INSTALL_DIR` overrides it). To
**uninstall**, remove the binary and — after review — the local state:

```sh
rm -f ~/.local/bin/shuhpc
# WARNING: deletes ALL profiles, tokens, logs and audit records. Back up first.
rm -rf ~/.shuhpc
```

<details>
<summary>Install from source (Python 3.10+)</summary>

```sh
pip install git+https://github.com/bluemoon-o2/shuhpc-cli.git
# or from a local clone: pip install .
```

The release wheel with native helpers is tagged Linux x86_64. A source build needs Cargo to
bundle the helpers (`SHUHPC_SKIP_RUST_BUILD=1` makes a source-only wheel); the helpers build on
first use otherwise. Other platforms only support commands that do not need Linux helpers.

```sh
bash scripts/build-binary.sh        # PyInstaller single-file binary -> dist/shuhpc
```

</details>

## Authentication

`shuhpc login` reuses a valid local token, otherwise imports a **Firefox** browser session,
otherwise opens the platform page and waits for sign-in. Chrome/Edge import is not supported.

```sh
shuhpc login                        # reuse/import, then open browser if needed
shuhpc login --timeout 300          # browser wait in seconds (default 180)
shuhpc login --no-browser           # reuse an existing session only
shuhpc logout                       # clear the local token
```

Tokens live per profile in `~/.shuhpc/config.json` with mode `0600` and are redacted from logs.
They expire in ~24 h with no proactive refresh; on `AuthError` (exit 2), log in again. Tokens are
never printed **unless you explicitly run `shuhpc token show`**. There is no `--token` flag or
password login, so credentials never enter argv, shell history or process listings.

**CI / agents / headless** — first log in locally, then export the token into the environment.
`SHUHPC_TOKEN` is read by the CLI and takes precedence over the config file (it is
profile-independent):

```sh
shuhpc login                                  # once, on a machine with Firefox
export SHUHPC_TOKEN="$(shuhpc token show)"     # or: eval "$(shuhpc token show --shell)"
shuhpc quota --json                            # headless call now authenticated
```

`shuhpc token show` prints the bare token by default, `--shell` prints a copy-pasteable
`export SHUHPC_TOKEN='...'` line, and `--json` prints `{"token":"..."}`; add `--profile <name>`
to select a profile. Call it **only when the user explicitly asks to export credentials** —
anyone who sees its output can act as that user. Store the value as a masked CI secret and rotate
it on the same ~24 h cadence. A GitHub Actions example is in
[docs/authentication.md](docs/authentication.md); full detail in the same page.

## Core workflows

Read-only commands return structured results; `gpu status` needs no login:

```sh
shuhpc gpu status                   # platform GPU totals
shuhpc gpu list --brief             # my live containers
shuhpc quota ; shuhpc whoami        # quota; identity (--full for department/email)
shuhpc job list --status statR,statQ ; shuhpc volume list
shuhpc usage --days 30 --json       # consumption analysis
```

Sample result (`shuhpc gpu status --json`, compact):

```json
[{"gpuModel":"A100","total":80,"allocated":64,"free":16}]
```

Containers and jobs:

```sh
shuhpc gpu create --name train --gpu-model A100 --wait --json   # --wait returns the resolved id
shuhpc exec --id <container-id> --command "python train.py" --json
shuhpc --dry-run gpu delete <container-id> ; shuhpc gpu delete <container-id> --yes
shuhpc job cancel <job-id> --yes ; shuhpc job resume <job-id>
```

`exec --command` is non-interactive, has a hard `--timeout` (default 10 s) and propagates the
remote exit code. `gpu create` auto-selects a template/volumes unless you pin `--template-id` and
`--volume`. Destruction is irreversible and requires `--yes` in scripts.

`file` commands target **either a volume or a container** — pick exactly one:

```sh
shuhpc file list -v <volume-id> --path /datasets --json
shuhpc file upload -v <volume-id> -l ./data.csv --path /datasets
shuhpc file list --id <container-id> --path /home/jovyan --json
```

`-v/--volume <volume-id>` uses direct HTTP transfer; `--id <container-id>` uses the FUSE channel.
`--path` is the **target directory**, not a file path — verify with `file list --json`.

## Command reference

- [docs/commands.md](docs/commands.md) — full command/flag reference; also `shuhpc --help` and
  `shuhpc <resource> <verb> --help`.
- [llms.txt](llms.txt) — compact agent index; `shuhpc prompt` — interactive browser (TTY only).
- `shuhpc mcp list --json` — live MCP catalog with JSON Schemas.

Global options go **before** the subcommand; local options (`--wait`, `--brief`, `--json`) after.

## Output and exit codes

stdout carries only the result (JSON by default, regardless of TTY); stderr carries progress and
diagnostics. `--output json|table|text|yaml` selects a format, `--no-json` means `table`,
`--query '<JMESPath>'` projects fields in **every** format (table and dry-run/ack results too),
and `--brief` respects `--output`. `--compact`/`--pretty` control JSON indentation;
`--json`/`--no-json` are shorthands.

Every failure emits a JSON envelope on stderr with `error.type`, `error.exit_code` and an
optional `error.status_code` (HTTP status from the platform):

```json
{"ok":false,"error":{"type":"AuthError","message":"Not logged in. Please run shuhpc login first","exit_code":2}}
```

| Code | Meaning | Code | Meaning |
|---:|---|---:|---|
| 0 | Success | 5 | Configuration error |
| 1 | General / API error | 6 | Unused / reserved |
| 2 | Not logged in / token expired | 7 | Destructive op refused without `--yes` |
| 3 | Login failed | 8 | Cancelled by the user |
| 4 | Resource not found | 64 | Usage error (bad option/argument) |

`error.type` ∈ `ShuhpcError`, `AuthError`, `LoginError`, `NotFoundError`, `APIError`,
`ConfigError`, `ConfirmationRefusedError`, `UserCancelledError`, `UsageError` (unexpected
exceptions report their Python class). `doctor` returns 1 when a check fails; `exec --command`
returns the remote command's exit code.

```sh
shuhpc gpu delete 48075 --yes 2>shuhpc.err; code=$?
case "$code" in
  0)    echo "deleted" ;;
  7|8)  jq -r '.error.message' shuhpc.err ;;   # ask the user, do not blindly retry
  64)   jq -r '.error.message' shuhpc.err ;;   # fix the invocation
  *)    jq -r '.error | "\(.type): \(.message)"' shuhpc.err; exit "$code" ;;
esac
```

Full contract: [docs/output-contract.md](docs/output-contract.md).

## Automation and CI

1. **Preview then commit:** `--dry-run` resolves the plan and exits 0; in JSON it prints
   `{"dry_run":true,"action":...,"target":...,...}`.
2. **Confirm consciously:** writes refuse with exit 7 in non-interactive shells; add `--yes`
   only after verifying the dry-run and user intent.
3. **Wait for readiness:** `--wait` works in every format (including JSON/MCP) and returns the
   resolved container id.
4. **Bound every wait:** subprocess calls have hard timeouts; tune `exec --timeout` and
   `login --timeout`.

```sh
shuhpc --dry-run --json gpu create --name train --gpu-model A100
shuhpc gpu create --name train --gpu-model A100 --wait --json | jq -r '.id'
```

**Idempotency warning:** auto-selected templates/volumes can change on retry, so pin
`--template-id`/`--volume` for repeatable runs and re-check `gpu list --json` before retrying a
write. Retry read-only exit 1 with backoff; on exit 2 refresh the token; on exit 64 fix args;
never blindly retry exit 7/8. See [docs/automation.md](docs/automation.md).

## MCP server

`shuhpc mcp serve` is a stdio server using the official MCP SDK; tools go through the same CLI
path, so dry-run, profiles, formats, envelopes and exit codes match. `shuhpc mcp list --json`
is the live tool catalog. Every tool accepts `query`/`output`/`profile`/`compact`, advertises
read-only/destructive/idempotent hints, and returns `structuredContent` where supported.
`volume mount`, `prompt` and `mcp serve` are intentionally **not** tools: they block the server,
need a TTY, or would recurse. Full catalog: [docs/mcp.md](docs/mcp.md).

## Agent skill

Use the `shuhpc-ops` skill when a task involves HPC5000/Ziqiang 5000 GPU containers, CPU jobs,
quotas, volumes, files, SSH or platform commands — especially when the agent does not know the
syntax. Install/update with `npx skills add bluemoon-o2/shuhpc-cli` and restart the agent.
Details: [docs/skills.md](docs/skills.md).

## Troubleshooting

Run `shuhpc doctor` first (read-only) and inspect `shuhpc log --audit` for completed operations.

| Symptom | Fix |
|---|---|
| Exit 2 / "Not logged in" | `shuhpc login`, or set `SHUHPC_TOKEN`; tokens expire in ~24 h. |
| Exit 64 | Globals go before the subcommand; check `shuhpc --help`. |
| Exit 7/8 on a write | Confirm intent, then add `--yes`. |
| "Rust binary missing" | Helpers build on first `exec`/`mount`; prebuild with Cargo on Linux. |
| Mount will not unmount | Install `fuse3`, use `volume umount`; never `pkill -f shuhpc-fuse`. |
| Empty/odd file list | `--path` is a directory; check `--id` vs `--volume`. |
| Command hangs | Add `--timeout` to `exec`; check state with `gpu list`. |

Job status filters: `statR` running · `statQ` queued · `statH` held · `statS` suspended ·
`statE` ended · `statC` completed · `statT` transferring · `statW` waiting · `change` changing.

More: [docs/troubleshooting.md](docs/troubleshooting.md),
[docs/platform-notes.md](docs/platform-notes.md).

## Limitations

Standard notebook-style GPU containers and CPU jobs only; `prompt` and interactive `exec` need a
TTY. Browser import is Firefox-only and locked to the default host (custom `SHUHPC_BASE` needs
`SHUHPC_TOKEN`). No password login. `volume mount` is read-only and foreground-blocking. GPU
consumption is reported in **weighted GPU hours (`GPU h`)**, not wall time — see
[docs/billing.md](docs/billing.md).

## License

MIT — see [LICENSE](LICENSE).
