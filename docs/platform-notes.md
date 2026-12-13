# Platform notes

Purpose: platform-side behaviour and quirks that affect `shuhpc`, so agents do not fight the API
or recommend unsupported workarounds. These notes reflect the current client implementation; the
web platform can change, so treat live responses as authoritative.

## Base URL and API layout

The default base is `https://hpc5000.shu.edu.cn` (`SHUHPC_BASE` overrides it). The client uses
several prefixes internally:

| Prefix | Path | Used for |
|---|---|---|
| `api` | `/api` | user info, CPU jobs, quota/usage |
| `kubegpu/api` | `/kubegpu/api` | notebooks, templates, volumes, ports |
| `kubegpu/go` | `/kubegpu/go` | PV file tree, upload/download, terminal channel |

`shuhpc env --json` reports the resolved base URL and profile.

## Containers

- Only standard notebook-style GPU containers are supported. Destroyed containers are reported as
  `Succeeded` and kept indefinitely; `gpu list` filters them unless `--all` or
  `--status Succeeded` is given.
- Container creation needs at least one data volume. The platform has **no create-volume API**
  (`POST /kubegpu/api/volume` returns "Request method POST not supported"): an administrator must
  create volumes in the web UI. If the volume list is empty, `gpu create` fails with a hint.
- Auto-selected volumes prefer an unmounted one, then the least-mounted and largest. Pin with
  `--volume` for deterministic runs.
- A notebook may have multiple Pods/containers. `exec` defaults to the first one; pass `--pod`
  and `--container` to be explicit.
- Initialization after `gpu create` takes minutes; `--wait` polls until `Running` and includes the
  resolved container id in the result.

## Files and volumes

- Legacy `/pv/*` upload/download endpoints are broken server-side (they look for a nonexistent
  `nfs-pod` and return HTTP 500). The CLI routes all volume reads/writes through the
  container-scoped `/kubegpu/go/{upload,download}` path instead. **Do not hand-write curl calls to
  the legacy endpoints** — use `shuhpc file upload/download`.
- `file upload --path` is a **target directory**; the filename comes from the local file. A wrong
  path produces no error, just a file in the wrong place — verify with `file list --json`.
- `volume mount` is read-only and foreground-blocking; it opens a FUSE channel through a
  container-scoped Pod. It builds the Rust helper on first use and is not an MCP tool.
- To clean up a stuck mount, match the process by exact name (`comm == shuhpc-fuse`), never
  `pkill -f shuhpc-fuse` — that pattern also matches the shell running the command.

## SSH and port forwarding

`shuhpc ssh --id <id>` starts `sshd` in the container (default `ccgo start`), verifies the
forwarded port and prints a copyable `ssh` command. The SSH password shown by `gpu detail` is the
container's `version` value. Ports can be managed directly with `gpu port add/del`.

## Usage accounting

- Reported "GPU hours" are weighted, not wall-clock; quota is deducted in core-hours. See
  [billing.md](billing.md).
- Daily figures are estimates: the platform exposes only cumulative consumption, so the CLI
  spreads it across a container's lifetime.
- Timestamps from the platform are Asia/Shanghai local time; `usage` normalises them internally.

## Output and status conventions

- Use JSON plus `--query` rather than tables: tables contain ANSI colour and can carry Chinese
  headers from the platform. `--json` is the default regardless of TTY.
- CPU job status values are platform codes (`statR`, `statQ`, …); see
  [troubleshooting.md](troubleshooting.md).
- Usage's interactive view is provided by the bundled Rust frontend when available; without it
  the CLI falls back to static text.
