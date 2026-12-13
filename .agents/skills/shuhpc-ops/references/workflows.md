# Common workflows

Purpose: end-to-end recipes for recurring Ziqiang 5000 / HPC5000 tasks. All commands assume the
conventions in `SKILL.md`: JSON on stdout, global flags before subcommands, and confirmation before
`--yes`.

## Inspect the platform

```sh
shuhpc doctor                                   # healthy environment first
shuhpc gpu status --json                        # public totals, no login needed
shuhpc quota --json
shuhpc --query '[].{id:id,name:showName,status:status}' gpu list --json
shuhpc usage --days 30 --json --query 'quota'
```

## Create and use a GPU container

```sh
shuhpc gpu templates --gpu-model A100 --brief --json
shuhpc --dry-run --json gpu create --name train --gpu-model A100
shuhpc gpu create --name train --gpu-model A100 --wait --json   # id in the result
shuhpc exec --id <id> --command 'nvidia-smi -L' --timeout 30 --json
```

For long-running work, start it detached inside the container (`nohup python train.py > train.log
2>&1 &`) instead of holding an `exec --command` open.

## Move files

```sh
# Data volume: direct HTTP via the container-scoped channel
shuhpc file list -v <volume-id> --path /datasets --json
shuhpc file upload -v <volume-id> -l ./data.csv --path /datasets --json
shuhpc file download -v <volume-id> -r /datasets/data.csv -l ./data.csv --json

# Container: FUSE channel
shuhpc file list --id <container-id> --path /home/jovyan --json
```

`--path` is a target directory. Verify after transfer with `file list --json`.

## Manage CPU jobs

```sh
shuhpc job list --status statR,statQ --json
shuhpc --dry-run --json job cancel <id>          # preview
shuhpc job cancel <id> --yes --json              # only after confirming user intent
shuhpc job suspend <id> --yes --json
shuhpc job resume <id> --json
```

## SSH access

```sh
shuhpc ssh --id <id> --port 3333 --user jovyan --json
# prints a copyable ssh command; gpu detail <id> shows the SSH password
shuhpc gpu port add --id <id> --port 8888 --json
shuhpc gpu port del --id <node-port-id> --json
```

## Automate safely

```sh
shuhpc --dry-run --json gpu create --name train --gpu-model A100    # resolve plan
# ... confirm with the user, pin template/volume ...
shuhpc gpu create --name train --gpu-model A100 --template-id 12 --volume 7 --wait --json \
  | jq -r '.id'
```

Retry rules: read-only exit 1 → backoff; exit 2 → refresh token; exit 7/8 → ask the user;
exit 64 → fix arguments. Re-check `gpu list --json` before retrying writes because auto-selected
templates/volumes can change. See
[automation.md](https://github.com/bluemoon-o2/shuhpc-cli/blob/main/docs/automation.md).

## Headless/CI auth

```sh
# once, on a desktop with Firefox
shuhpc login
# only when explicitly asked to export credentials:
export SHUHPC_TOKEN="$(shuhpc token show)"
```

Store the token as a masked CI secret, rotate about daily, and never place it in argv. See
[authentication.md](https://github.com/bluemoon-o2/shuhpc-cli/blob/main/docs/authentication.md).
