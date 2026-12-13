# Billing and quota units

Purpose: explain what the platform's "GPU hours" mean and how the CLI converts them, so agents do
not report misleading runtimes or costs. The numbers below are derived from `src/shuhpc/usage.py`;
the live platform remains authoritative for exact prices.

## Weighted hours vs real hours

The platform's "card hours" / "GPU hours" are a **weighted** quantity, not wall-clock time. Each
template has a `pricing` weight:

- weighted card-hours = real card-hours × `pricing`
- real card-hours = weighted card-hours ÷ `pricing`

Quota deduction is in **core-hours**:

- core-hours = weighted card-hours × **80**
- core-hours per real hour = `pricing` × 80

Approximate weights encoded by the platform:

| Model | `pricing` | Core-hours / real hour | Real ¥ / hour |
|---|---:|---:|---:|
| 3090 | 0.3 | 24 | ¥1.15 |
| 4090 | 0.4375 | 35 | ¥1.68 |
| A100 | 1.0 | 80 | ¥3.84 |
| H20 | 1.5 | 120 | ¥5.76 |

Because the weight is already included in reported card-hours, a single conversion applies to
money:

- ¥ per weighted card-hour = **3.84** (model-independent)
- ¥ per core-hour = 3.84 / 80 = **0.048**

`shuhpc quota` shows total/used/remaining machine-hours in the platform's core-hour basis.
`shuhpc usage --json` exposes these fields:

```json
{
  "quota": {
    "total_core_hours": 200000.0,
    "used_core_hours": 130812.0,
    "remaining_core_hours": 69188.0,
    "used_percent": 65.4,
    "yuan_total": 9600.0,
    "yuan_left": 3321.0,
    "yuan_per_core_hour": 0.048,
    "core_hours_per_weighted_card_hour": 80.0
  },
  "burn_rate_core_hours_per_day": 1234.5,
  "runway_days": 56.0,
  "daily": [{"date": "2026-12-01", "core_hours": 12.3}],
  "daily_real": [{"date": "2026-12-01", "real_hours": 5.4}]
}
```

`daily` is the quota/core-hour basis; `daily_real` is the human-facing real card-hour basis used
by the chart. `daily_by_model` aligns to `daily` and lets the interactive view switch models.

## Reporting rules

- Use the unit symbol **`GPU h`** (or `GPU hours`), never a bare `h`. A bare `h` would be confused
  with wall-clock time; on a 4090 the two differ by ~2.29×.
- Do **not** say "N days remaining" unless you state the assumed burn rate. Prefer "runnable GPU
  hours" / `runway_days` at the current `burn_rate_core_hours_per_day`.
- The daily distribution is an **estimate**: the CLI spreads each container's cumulative
  consumption across its lifetime because the platform does not expose per-day details.
- Quota is deducted in core-hours, so "how long can this run" depends on the model's `pricing`;
  divide core-hours by `pricing × 80` to get real hours for a chosen model.

## Inspecting consumption

```sh
shuhpc quota --json
shuhpc usage --days 30 --json
shuhpc usage --json --query 'quota.{remaining:remaining_core_hours,yuan:yuan_left}'
shuhpc --query '[].{name:showName,gpu:sysPodTemplates.gpu,spent:expenditureFormat}' gpu list --json
```

`gpu list` shows each container's weighted `expenditureFormat` and its estimated ¥ spend;
`gpu templates` shows price per real hour. See [commands.md](commands.md) for flags.
