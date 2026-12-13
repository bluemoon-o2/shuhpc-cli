## shuhpc CLI {{VERSION}}

Released {{DATE}}.

### Changes

{{CHANGES}}

### Highlights

- **Unified command tree** — query resources, create and manage containers, submit and control
  jobs, mount volumes and transfer files through one `resource -> verb` hierarchy.
- **Scriptable by default** — JSON on stdout, diagnostics on stderr, structured error envelopes
  and documented exit codes. `--query` (JMESPath), `--output`, `--compact`/`--pretty`,
  `--profile` and `--dry-run` are available on every command.
- **GPU accounting** — reports consumption in GPU hours (`GPU h`).
- **MCP server** — `shuhpc mcp serve` exposes the same commands as tools through the official MCP
  SDK, so agent calls follow the same output and error contract.
- **Agent skill** — a vendor-neutral `SKILL.md` is published in the repository. Install it with
  `npx skills add bluemoon-o2/shuhpc-cli`.
- **Flexible distribution** — a standalone binary that needs no Python runtime, plus a Python
  wheel and source distribution.

### Installation

```sh
curl -fsSL https://raw.githubusercontent.com/bluemoon-o2/shuhpc-cli/main/install.sh | bash
```

Or install from source with Python 3.10 or newer:

```sh
pip install git+https://github.com/bluemoon-o2/shuhpc-cli.git
```

### Verify

```sh
shuhpc --version
shuhpc doctor
```

See the [README](https://github.com/bluemoon-o2/shuhpc-cli#readme) for the full command reference.
