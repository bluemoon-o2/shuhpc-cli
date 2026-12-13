# Agent skill

Purpose: explain the `shuhpc-ops` agent skill, how to install and update it, and when an agent
should reach for it versus the MCP server or the plain CLI.

The skill is a vendor-neutral `SKILL.md` file that teaches an agent how to operate the Shanghai
University HPC5000 / Ziqiang 5000 (自强5000) platform with `shuhpc`. It works with Claude Code,
OpenAI Codex and other compatible agents and is published from the same repository as the CLI.

## Install / update

```sh
npx skills add bluemoon-o2/shuhpc-cli
```

Restart the agent after installing or updating. Confirm the skill loaded by asking it to list GPU
containers or check quota — it should reach for `shuhpc` without being told the command name.
The installer prompts for the target client; the three bundled copies are kept byte-identical:

- `.agents/skills/shuhpc-ops/SKILL.md`
- `.claude/skills/shuhpc-ops/SKILL.md`
- `plugins/shuhpc-ops/skills/shuhpc-ops/SKILL.md`

Each copy ships a `references/commands.md` (and related files) with the detailed command and
workflow material, so the main `SKILL.md` stays short enough for an agent's context.

## When to use it

Use the skill whenever the user mentions:

- HPC5000, Ziqiang 5000 / 自强5000, `shuhpc`, `shuhpc-cli`, `shu-ai`;
- GPU containers / notebooks / pods, quotas, CPU jobs, data volumes or mounts;
- running commands inside a container, SSH tunnels or port forwarding;
- checking GPU usage, moving data to/from the platform, or cleaning up a mount;
- quota/billing questions ("how long can this run", GPU hours).

It is **not** for general SSH/host administration, Kubernetes cluster management, or writing a new
platform API client.

## Decide between skill, MCP and CLI

- **Skill** — instructions and pitfalls; best when the agent needs to understand *how* to operate.
- **MCP** — ~31 callable tools over stdio; best for direct tool calls with structured results.
  See [mcp.md](mcp.md) and `shuhpc mcp list --json`.
- **CLI** — explicit commands in scripts; see [commands.md](commands.md) and
  [output-contract.md](output-contract.md).

All three share the same behaviour: JSON-first output, `--query`, error envelopes, exit codes,
profiles and dry-run.

## Safety rules the skill enforces

- Confirm user intent before adding `--yes` to destructive operations (`gpu delete`, `job cancel`,
  `suspend`, `volume umount`, uploads that overwrite).
- Preview changes with `--dry-run`; re-check state before retrying writes because auto-selected
  templates/volumes can change.
- Call `shuhpc token show` **only when the user explicitly asks to export credentials**; its output
  is a live token. Prefer `SHUHPC_TOKEN` as a CI secret otherwise.
- Run `shuhpc doctor` first when the environment looks unhealthy.
- Prefer `exec --command` with a bounded `--timeout` over interactive terminals.
