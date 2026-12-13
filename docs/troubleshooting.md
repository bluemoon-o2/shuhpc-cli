# Troubleshooting

Purpose: symptom → cause → fix for the common `shuhpc` failures. Always start with the read-only
health check:

```sh
shuhpc doctor              # CLI, FUSE tools, native helper, login, credential exposure, config mode
shuhpc doctor --json
shuhpc log --audit         # what completed, with status ok/error
shuhpc log --audit --grep gpu.delete --lines 50
```

## Quick reference

| Symptom | Likely cause | Fix |
|---|---|---|
| `AuthError` / exit 2 | No token, or a ~24 h token expired | `shuhpc login`; in headless/CI set or refresh `SHUHPC_TOKEN`. |
| `LoginError` / exit 3 | Browser sign-in not detected within `--timeout` | Finish login in Firefox, retry, or raise `--timeout`; headless: `login --no-browser` with an existing session. |
| Exit 64 | Unknown option / missing argument | Global flags go **before** the subcommand; check `shuhpc --help`. |
| Exit 7 | Destructive command refused (non-interactive) | Verify `--dry-run`, confirm intent, then add `--yes`. |
| Exit 8 | User declined confirmation | Re-run and confirm if intended. |
| `ConfigError` / exit 5 | Bad config, invalid `--query`, or unsupported output | Fix the expression/format; supported formats: `json`, `table`, `text`, `yaml`. |
| "Rust binary missing" | Native helper not built yet | It builds automatically on first `exec`/`volume mount`; on Linux prebuild with `cargo build --release --manifest-path mount/Cargo.toml`. |
| Mount will not unmount | Missing `fusermount`, or stale mount | Install `fuse3`; use `shuhpc volume umount <mountpoint>`. |
| Terminal disappears when cleaning mounts | `pkill -f shuhpc-fuse` matches its own shell | Use `ps -eo pid,comm \| awk '$2=="shuhpc-fuse" {print $1}'` and kill the exact pids. |
| Empty or odd `file list` | Wrong target or `--path` is not a directory | Use `--volume <id>` *or* `--id <id>`; `--path` is a directory; verify with `file list --json`. |
| `gpu create` says no resources | No enabled template for the model / no capacity | Check `gpu status` and `gpu templates --gpu-model ...`; retry later. |
| Command hangs | Interactive wait with no TTY, or long remote task | Use `exec --command` with `--timeout`; for long jobs use `nohup ... &` inside the container. |
| Wrong account / missing data | Wrong profile | `shuhpc env --json`, `shuhpc profile list`, `--profile <name>`. |
| "No credentials in Firefox" | No Firefox login for the platform, or custom host | Log in to the platform in Firefox, or use `SHUHPC_TOKEN`. |

## Token expiry

Imported tokens last about 24 hours with no proactive refresh. On exit 2, either run
`shuhpc login` again or rotate the `SHUHPC_TOKEN` secret. To inspect auth state without printing
the token: `shuhpc env --json` reports `logged_in` and `profile`. To export a credential, use
`shuhpc token show` **only when the user explicitly asks** — see
[authentication.md](authentication.md).

## Native helper first use

On Linux from source, `exec` and `volume mount` build the Rust helper into the user cache on
first use. `shuhpc doctor` warns if it is missing. The build needs a Rust toolchain; release
wheels and the standalone binary already bundle it. Set `SHUHPC_SKIP_RUST_BUILD=1` only for a
deliberately source-only wheel.

## Platform job status codes

Use with `shuhpc job list --status <codes>` (comma-separated). These are platform values; the
platform is authoritative if it adds new ones.

| Code | Meaning | Code | Meaning |
|---|---|---|---|
| `statR` | Running | `statE` | Ended |
| `statQ` | Queued | `statC` | Completed |
| `statH` | Held / reserved | `statT` | Transferring |
| `statS` | Suspended | `statW` | Waiting |
| `change` | Changing state | | |

More platform quirks in [platform-notes.md](platform-notes.md); output/exit semantics in
[output-contract.md](output-contract.md).
