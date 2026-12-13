"""Quota and consumption analysis.

Answers three questions:
1. How much quota is left, and how long can it run the available GPU models
2. How the quota was spent, per day
3. How many more days it can last at the current rate

GPU hours are reported per model. Daily figures are estimates derived from cumulative
consumption and container lifetimes; stopped containers are not billed. JSON output
includes the underlying fields for callers that need them.
"""

from __future__ import annotations

import re
import shutil
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

# Platform billing rules
# The timestamps returned by the platform are local time (Asia/Shanghai); use timezone-aware
# datetime objects throughout so they don't disagree with `date` / UTC logs inside containers.
CST = timezone(timedelta(hours=8))

# Weighted card-hours -> core-hours / RMB; both coefficients are constants (pricing is already
# reflected in the card-hours)
CORE_HOURS_PER_CARD_HOUR = 80.0
YUAN_PER_CARD_HOUR = 3.84
# So "yuan/core-hour" is a single constant: 3.84 / 80 = 0.048; the quota's ¥ value is
# model-independent
YUAN_PER_CORE_HOUR = YUAN_PER_CARD_HOUR / CORE_HOURS_PER_CARD_HOUR

# Fill blocks for the curve/heatmap (8 sub-cell levels, smoother than full cells in terminal fonts)
FILL_BLOCKS = " \u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588"

# Heatmap intensity characters (level 0 is empty)
HEAT_CHARS = "·░▒▓█"
# Curve characters (8 levels)
WEEKDAY_LABELS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

# The platform emits Chinese unit tokens; keep them as \u escapes so no literal CJK remains in
# source while still matching the wire format exactly. The "core" prefix modifies both hours and
# minutes, so allow an optional core/card prefix before the unit; otherwise the sub-hour minute
# token would be dropped entirely.
_DURATION_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:[\u6838\u5361]\s*)?(\u5c0f\u65f6|\u5206\u949f|\u5206|\u79d2)"
)


# Horizontal progress-bar blocks: full cell + 1/8 horizontal blocks (like Claude Code's
# ProgressBar)
BAR_BLOCKS = (" ", "\u258f", "\u258e", "\u258d", "\u258c", "\u258b", "\u258a", "\u2589", "\u2588")


def progress_bar(ratio: float, width: int | None = None) -> str:
    """Overall quota progress bar: full cells █, with the partial cell filled in eighths ▏▎▍▌▋▊▉.

    The width shrinks with the terminal so it won't wrap on narrow terminals.
    """
    if width is None:
        width = max(10, min(36, shutil.get_terminal_size((80, 24)).columns - 34))
    ratio = min(1.0, max(0.0, ratio))
    whole = int(ratio * width)
    bar = BAR_BLOCKS[-1] * whole
    if whole < width:
        bar += BAR_BLOCKS[int((ratio * width - whole) * len(BAR_BLOCKS))]
        bar += BAR_BLOCKS[0] * (width - whole - 1)
    return bar


def framed_progress_bar(ratio: float, width: int | None = None) -> str:
    """Framed progress bar: ``[█████▏    ] 34.8%``.

    The frame is there because a bare run of block characters doesn't read as "a progress bar" —
    without boundaries the reader has to count the cells first.
    """
    return "[" + progress_bar(ratio, width) + "]"


# ANSI escape sequences (color/reverse); must be ignored when computing display width
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def display_width(text: str) -> int:
    """Terminal display width: CJK and full-width symbols count as 2 columns, ANSI escapes don't.

    Python's ``:<10`` pads by **character count**, which misaligns CJK labels, so compute it
    ourselves. Colored strings (e.g. ``\x1b[7m Overview \x1b[0m``) also often need measuring —
    escape sequences take up no columns in the terminal, so counting them shifts all following
    coordinates.
    """
    return sum(
        2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in _ANSI_RE.sub("", text)
    )


def pad(text: str, width: int) -> str:
    """Left-align by display width, padding with spaces."""
    return text + " " * max(0, width - display_width(text))


def fill_char(fraction: float) -> str:
    """Map a 0–1 fill ratio to an 8-level block character (sub-cell resolution).

    A character cell has 8 vertical sub-cells; using only the full block █ quantizes the curve
    into steps, while grading with ▁▂▃▄▅▆▇ draws a much smoother trend at the same height.
    Terminal ASCII charts (such as the tcharts / asciichart family) get their vertical resolution
    from the sub-cell precision built into the characters, not from drawing more rows.
    """
    fraction = min(1.0, max(0.0, fraction))
    return FILL_BLOCKS[round(fraction * (len(FILL_BLOCKS) - 1))]


def parse_duration(text: str | None) -> float:
    """Parse platform duration strings like ``122 card-hours 38 min`` / ``11 min`` into hours.

    When only the minutes unit appears, treat it as minutes (the platform uses it for the
    fraction of an hour under 1 hour).
    """
    if not text:
        return 0.0
    total = 0.0
    for value, unit in _DURATION_RE.findall(text):
        v = float(value)
        if unit in ("\u5361\u5c0f\u65f6", "\u6838\u5c0f\u65f6", "\u5c0f\u65f6"):
            total += v
        elif unit in ("\u5206", "\u5206\u949f"):
            total += v / 60
        else:
            total += v / 3600
    return total


def parse_quota(text: str | None) -> float:
    """``200000 core-hours`` / ``130812 core-hours 59 core-minutes`` → number of core-hours."""
    return parse_duration(text)


def core_hours_per_card_hour() -> float:
    """How many core-hours are deducted per **weighted card-hour**. Constant 80 — because the
    weight is already included in the card-hours."""
    return CORE_HOURS_PER_CARD_HOUR


def core_hours_per_real_hour(pricing: float | None) -> float:
    """How many core-hours are deducted per **real card-hour** = pricing × 80.

    This is where the model difference lies: 4090 = 35, A100 = 80, H20 = 120, 3090 = 24.
    """
    return (pricing or 1.0) * CORE_HOURS_PER_CARD_HOUR


def yuan_per_real_hour(pricing: float | None) -> float:
    """Cost per real card-hour = pricing × 3.84 (4090 ¥1.68, A100 ¥3.84, H20 ¥5.76)."""
    return (pricing or 1.0) * YUAN_PER_CARD_HOUR


def yuan_per_card_hour(pricing: float | None = None) -> float:
    """Cost per weighted card-hour. Constant ¥3.84 — model-independent."""
    return YUAN_PER_CARD_HOUR


@dataclass
class ContainerUsage:
    """Consumption and lifetime interval of a single container."""

    id: int
    name: str
    gpu_model: str
    pricing: float
    card_hours: float  # weighted card-hours (platform basis) = real card-hours × pricing
    start: datetime | None
    end: datetime | None

    @property
    def real_hours(self) -> float:
        """Real card-hours = weighted card-hours / pricing. This is the actual "how long it ran"."""
        return self.card_hours / (self.pricing or 1.0)

    @property
    def core_hours(self) -> float:
        """Quota deducted (core-hours) = weighted card-hours × 80."""
        return self.card_hours * CORE_HOURS_PER_CARD_HOUR

    @property
    def yuan(self) -> float:
        return self.card_hours * YUAN_PER_CARD_HOUR

    @property
    def running(self) -> bool:
        return self.end is None


def _parse_dt(value: str | None) -> datetime | None:
    """Parse a platform timestamp (local time UTC+8), returning a timezone-aware datetime."""
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(value[:19], fmt).replace(tzinfo=CST)
        except ValueError:
            continue
    return None


def collect_containers(notebooks: list[Any], now: datetime | None = None) -> list[ContainerUsage]:
    """Convert a list of containers into consumption records.

    ``expenditure`` (card-seconds) is the authoritative value; fall back to ``expenditureFormat``
    text when it's missing.
    """
    now = now or datetime.now(CST)
    out: list[ContainerUsage] = []
    for nb in notebooks:
        tpl = getattr(nb, "sysPodTemplates", None)
        pricing = float(getattr(tpl, "pricing", 1.0) or 1.0)
        card_seconds = getattr(nb, "expenditure", None)
        if card_seconds:
            card_hours = float(card_seconds) / 3600
        else:
            card_hours = parse_duration(getattr(nb, "expenditureFormat", None))
        start = _parse_dt(getattr(nb, "createTime", None))
        status = str(getattr(nb, "status", "") or "")
        updated = _parse_dt(getattr(nb, "updateTime", None)) or _parse_dt(
            getattr(nb, "lastDeductionTime", None)
        )
        end = None if status == "Running" else (updated or now)
        if end and start and end < start:
            end = start
        out.append(
            ContainerUsage(
                id=int(getattr(nb, "id", 0) or 0),
                name=str(getattr(nb, "showName", "") or ""),
                gpu_model=str(getattr(tpl, "gpuModel", None) or "unknown"),
                pricing=pricing,
                card_hours=card_hours,
                start=start,
                end=end,
            )
        )
    return out


def daily_series(
    containers: list[ContainerUsage],
    days: int = 30,
    today: date | None = None,
    model: str | None = None,
    metric: str = "core",
) -> list[tuple[date, float]]:
    """Daily consumption over the last ``days`` days, including today.

    Each container's cumulative consumption is spread evenly by day across its lifetime. When
    ``model`` is non-empty, only that GPU model is counted.

    ``metric`` selects the unit: ``"core"`` core-hours (quota basis, used to compute runway),
    ``"real"`` real card-hours (UI basis). Both use the same date grid and align element by
    element.

    Real card-hours are converted using **each container's own** weight: when a day's consumption
    contains both 4090s and A100s, dividing core-hours by a single weight would get one of them
    wrong, so the conversion can only be done at the container level.
    """
    today = today or datetime.now(CST).date()
    first = today - timedelta(days=days - 1)
    if metric not in ("core", "real"):
        raise ValueError(f"metric must be core/real, got {metric!r}")
    acc: dict[date, float] = defaultdict(float)
    for c in containers:
        if model and c.gpu_model != model:
            continue
        if c.card_hours <= 0 or not c.start:
            continue
        start_day = max(c.start.date(), first)
        end_day = min(
            (c.end or datetime.combine(today, datetime.max.time(), tzinfo=CST)).date(), today
        )
        if end_day < start_day:
            continue
        total = c.core_hours if metric == "core" else c.real_hours
        per_day = total / span_of(start_day, end_day)
        day = start_day
        while day <= end_day:
            acc[day] += per_day
            day += timedelta(days=1)
    return [
        (first + timedelta(days=i), acc.get(first + timedelta(days=i), 0.0)) for i in range(days)
    ]


def span_of(start_day: date, end_day: date) -> int:
    """How many calendar days the lifetime spans (inclusive). The spreading denominator, shared
    by both metrics."""
    return (end_day - start_day).days + 1


MONTH_ABBR = (
    "",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)
WEEKDAY_ABBR = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


# Time ranges selectable in the interactive view
RANGE_CHOICES = (7, 30, 90, 365)


def render_table(
    headers: list[str],
    rows: list[list[str]],
    aligns: list[str] | None = None,
    indent: str = "  ",
) -> list[str]:
    """Render a table with horizontal rules: top line, header, separator, data and bottom line
    are all required.

    Not using Rich: this output goes into the agent's context and must not contain ANSI escapes.
    Widths are computed by display width, so CJK columns won't misalign. ``aligns`` gives ``r``
    (right-aligned) or ``l`` (left-aligned) per column.
    """
    if not rows:
        return []
    cols = len(headers)
    aligns = aligns or ["l"] * cols
    widths = [
        max(
            display_width(headers[i]),
            max(display_width(row[i]) for row in rows),
        )
        for i in range(cols)
    ]

    def line(cells: list[str]) -> str:
        parts = []
        for i, cell in enumerate(cells):
            gap = widths[i] - display_width(cell)
            parts.append((" " * gap + cell) if aligns[i] == "r" else (cell + " " * gap))
        return indent + "  ".join(parts).rstrip()

    rule = indent + "─" * (sum(widths) + 2 * (cols - 1))
    out = [rule, line(headers), rule]
    # Rules between rows too: numeric columns are easy to misread across rows, so separate them
    for i, row in enumerate(rows):
        out.append(line(row))
        if i != len(rows) - 1:
            out.append(rule)
    out.append(rule)
    return out


def humanize(value: float) -> str:
    """Write a core-hour count in a short form for axis labels: 1234 → 1,234; 12345 → 12.3k."""
    if abs(value) >= 10000:
        return f"{value / 1000:.1f}k"
    return f"{value:,.0f}"


def curve(series: list[tuple[date, float]], height: int = 8) -> list[str]:
    """Daily consumption line chart: y-axis ticks + baseline + x-axis date labels.

    The line uses box-drawing characters ``─│`` plus rounded corners ``╭╮╰╯``; the y-axis is
    divided evenly into ticks based on the peak, and date labels are placed sparsely along the
    x-axis (dense labels would blur together). Each character is one column, so width = number
    of days.
    """
    values = [v for _, v in series]
    if not values:
        return []
    peak = max(values)
    n = len(values)
    if peak <= 0:
        rows = [0] * n
        rows_txt = ["0"] * height
    else:
        # The peak lands exactly on the top row: leaving headroom makes the highest point hang in
        # mid-air, looking like "a piece is missing from the top"
        rows = [round((1 - v / peak) * (height - 1)) for v in values]
        rows_txt = [humanize(peak * (1 - r / (height - 1))) for r in range(height)]

    grid = [[" "] * n for _ in range(height)]

    def put(row: int, col: int, ch: str) -> None:
        if 0 <= row < height and 0 <= col < n:
            grid[row][col] = ch

    for col, row in enumerate(rows):
        prev_row = rows[col - 1] if col else None
        next_row = rows[col + 1] if col + 1 < n else None
        # First lay down the full run of vertical lines spanning the gap
        neighbors = [r for r in (prev_row, next_row) if r is not None]
        for r in range(min(neighbors + [row]), max(neighbors + [row]) + 1):
            put(r, col, "│")
        # Then pick the corner character by "entry direction × exit direction":
        #   ╭ down+right   ╮ left+down   ╯ up+left   ╰ up+right   ─ left+right   │ up+down
        # Note smaller row numbers mean higher values, so nx > row is "going down".
        if prev_row is None and next_row is None:
            ch = "│"
        elif prev_row is None:
            ch = (
                "─"
                if next_row == row
                else ("╮" if next_row is not None and next_row > row else "╯")
            )
        elif next_row is None:
            ch = "─" if prev_row == row else ("╰" if prev_row < row else "╭")
        elif prev_row == row and next_row == row:
            ch = "─"
        elif prev_row == row:
            ch = "╮" if next_row > row else "╯"
        elif next_row == row:
            ch = "╰" if prev_row < row else "╭"
        else:
            ch = "│"
        put(row, col, ch)

    axis_w = max(display_width(r) for r in rows_txt) + 1
    # The top line + bottom baseline form a closed frame, so it reads as a chart rather than as
    # floating characters
    lines = [" " * axis_w + "┼" + "─" * n]
    for r in range(height):
        tick = rows_txt[r]
        if r == height - 1:
            body = "─" * n
        else:
            body = "".join(grid[r])
        lines.append(pad(tick, axis_w) + "┼" + body)

    # X axis: pick 4–6 evenly spaced date labels, avoiding the rightmost column (which hugs the
    # "today" label)
    step = max(1, n // 5)
    xaxis = [" "] * n
    for col in range(0, n, step):
        label = series[col][0].strftime("%m-%d")
        # Skip a label if it doesn't fit; better one fewer label than a truncated "09-2"
        if col + len(label) > n - 6:
            continue
        for i, ch in enumerate(label):
            xaxis[col + i] = ch
    lines.append(" " * axis_w + " " + "".join(xaxis))
    last = values[-1]
    lines.append(" " * axis_w + " " * max(0, n - 6) + f"Today {last:,.0f}")
    return lines


def _level(value: float, ceiling: float) -> str:
    """0 → empty cell, four color levels."""
    if value <= 0 or ceiling <= 0:
        return HEAT_CHARS[0]
    idx = min(len(HEAT_CHARS) - 1, int(value / ceiling * (len(HEAT_CHARS) - 1)) + 1)
    return HEAT_CHARS[idx]


def heatmap(series: list[tuple[date, float]], weeks: int | None = None) -> list[str]:
    """Week × weekday heatmap: columns = weeks (starting Monday), rows = weekdays, with English
    month abbreviations on top.

    The layout follows the terminal version of GitHub's contribution graph / gh contrib: only
    Mon/Wed/Fri are labeled on the left, with a ``Less ░▒▓█ More`` legend at the bottom. The color
    scale ceiling is the peak — machine-hour consumption often has one large container, and using
    the mean or a percentile would squash everyday usage into a single cell.
    """
    if not series:
        return []
    peak = max((v for _, v in series), default=0.0)
    first, last = series[0][0], series[-1][0]
    lookup = dict(series)
    cols: list[list[tuple[date, float]]] = []
    day = first - timedelta(days=first.weekday())
    grid_end = last + timedelta(days=6 - last.weekday())
    while day <= grid_end:
        cols.append(
            [(day + timedelta(days=i), lookup.get(day + timedelta(days=i), 0.0)) for i in range(7)]
        )
        day += timedelta(days=7)
    if weeks:
        cols = cols[-weeks:]

    gutter = 4  # "Mon" + a space
    # Month labels go on the column containing the 1st of that month, like GitHub's contribution
    # graph: when data starts mid-month, the padded first column may contain no 1st at all, so
    # fall back to the data date of the first column.
    labels = [""] * len(cols)
    for i, col in enumerate(cols):
        for day, _ in col:
            if day.day == 1:
                labels[i] = MONTH_ABBR[day.month]
                break
    if not any(labels):
        labels[0] = MONTH_ABBR[series[0][0].month]
    head_cells = [" "] * len(cols)
    last_label_at = -len(MONTH_ABBR[3])
    for i, label in enumerate(labels):
        # Labels are 3 columns wide: keep at least 3 columns apart (otherwise they blur into
        # "AuSep"), and don't draw one if it doesn't fit
        if not label or i - last_label_at < 3 or i + 3 > len(cols):
            continue
        for k, ch in enumerate(label):
            head_cells[i + k] = ch
        last_label_at = i
    lines = [" " * gutter + "".join(head_cells).rstrip()]
    for weekday in range(7):
        label = WEEKDAY_ABBR[weekday] if weekday % 2 == 0 else ""
        cells = "".join(_level(col[weekday][1], peak) for col in cols)
        lines.append((pad(label, gutter) + cells).rstrip())
    legend = f"Less{''.join(HEAT_CHARS[1:])}More"
    lines.append(pad("", gutter + 1) + legend + f"   {HEAT_CHARS[-1]} ≥ {peak:,.1f} GPU h")
    return lines


@dataclass
class UsageReport:
    total_core_hours: float
    used_core_hours: float
    remaining_core_hours: float
    series: list[tuple[date, float]]  # core-hours, quota basis
    containers: list[ContainerUsage]
    models: list[dict[str, Any]]
    burn_rate: float  # core-hours/day — the runway denominator must use the same unit as quota
    runway_days: float | None
    hours_left: float  # remaining quota = how many weighted card-hours (model-independent, ×80
    # gives core-hours)
    snapshot_at: datetime  # /quota snapshot time (quota is a real-time endpoint; this marks when
    # the data was fetched)
    model: str | None = None  # currently viewing only this model's daily series
    real_series: list[tuple[date, float]] = field(default_factory=list)  # real card-hours/day
    burn_rate_real: float = 0.0  # real card-hours/day

    def _daily_by_model(self, metric: str = "core") -> dict[str, list[float]]:
        """Per-model daily consumption, using exactly the same date grid as ``daily``.

        Use the same grid (same days, same today) so it aligns element by element with ``daily`` —
        once aligned, the frontend just slices by the same indices instead of computing dates
        separately.
        """
        if not self.series:
            return {}
        days = len(self.series)
        today = self.series[-1][0]
        out: dict[str, list[float]] = {}
        for m in self.models:
            name = m["gpu_model"]
            out[name] = [
                round(v, 2)
                for _, v in daily_series(
                    self.containers, days=days, today=today, model=name, metric=metric
                )
            ]
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_at": self.snapshot_at.isoformat(timespec="seconds"),
            "model": self.model,
            "quota": {
                "total_core_hours": round(self.total_core_hours, 1),
                "used_core_hours": round(self.used_core_hours, 1),
                "remaining_core_hours": round(self.remaining_core_hours, 1),
                "used_percent": round(100 * self.used_core_hours / self.total_core_hours, 1)
                if self.total_core_hours
                else None,
                "yuan_total": round(self.total_core_hours * YUAN_PER_CORE_HOUR, 0),
                "yuan_left": round(self.remaining_core_hours * YUAN_PER_CORE_HOUR, 0),
                "yuan_per_core_hour": YUAN_PER_CORE_HOUR,
                "core_hours_per_weighted_card_hour": CORE_HOURS_PER_CARD_HOUR,
            },
            "burn_rate_core_hours_per_day": round(self.burn_rate, 2),
            "burn_rate_real_hours_per_day": round(self.burn_rate_real, 2),
            "runway_days": round(self.runway_days, 1) if self.runway_days else None,
            "daily": [{"date": d.isoformat(), "core_hours": round(v, 2)} for d, v in self.series],
            # UI-basis daily series (real card-hours), same date grid as daily, aligned element by
            # element. The quota is measured in core-hours by the platform and can't be converted
            # to a single real card-hour, so the curve/heatmap use this series.
            "daily_real": [
                {"date": d.isoformat(), "real_hours": round(v, 2)} for d, v in self.real_series
            ],
            # Per-model daily series, aligned element by element with daily (shares daily's
            # dates). Switching models in the interactive view must actually change the curve —
            # if only one account-wide curve is given, the title changes but the chart doesn't.
            "daily_by_model": self._daily_by_model(),
            "daily_real_by_model": self._daily_by_model("real"),
            "by_model": self.models,
            "containers": [
                {
                    "id": c.id,
                    "name": c.name,
                    "gpu_model": c.gpu_model,
                    "pricing": c.pricing,
                    "weighted_card_hours": round(c.card_hours, 2),
                    "real_hours": round(c.real_hours, 2),
                    "core_hours": round(c.core_hours, 1),
                    "core_hours_per_real_hour": round(core_hours_per_real_hour(c.pricing), 1),
                    "yuan": round(c.yuan, 2),
                    "running": c.running,
                    "start": c.start.isoformat() if c.start else None,
                    "end": c.end.isoformat() if c.end else None,
                }
                for c in sorted(self.containers, key=lambda c: c.core_hours, reverse=True)
            ],
            "note": "GPU hours are reported per model; the daily distribution is an estimate "
            "spread over each container's lifetime.",
        }


def build_report(
    quota: dict[str, Any],
    notebooks: list[Any],
    templates: list[Any],
    days: int = 30,
    now: datetime | None = None,
    model: str | None = None,
) -> UsageReport:
    """Assemble the complete report. ``notebooks`` should include finished containers.

    ``model`` only affects the daily series (curve and heatmap); the quota is always account-wide.
    """
    now = now or datetime.now(CST)
    containers = collect_containers(notebooks, now=now)
    series = daily_series(containers, days=days, today=now.date(), model=model)
    real_series = daily_series(containers, days=days, today=now.date(), model=model, metric="real")

    total = parse_quota(quota.get("timeQuotaFormat"))
    used = parse_quota(quota.get("usedTimeFormat"))
    remaining = parse_quota(quota.get("unUsedTimeFormat")) or max(0.0, total - used)

    # Per-model conversion: take the pricing of that model's 1-GPU spec
    # Don't name the loop variable "model": that's the function parameter (model filter), and
    # overwriting it would silently break the filter
    by_model: dict[str, float] = {}
    for tpl in templates:
        gpu_model = str(getattr(tpl, "gpuModel", None) or "")
        price = float(getattr(tpl, "pricing", 0) or 0)
        count = int(getattr(tpl, "gpu", 1) or 1)
        if not gpu_model or not price:
            continue
        per_card = price / count
        if gpu_model not in by_model or per_card < by_model[gpu_model]:
            by_model[gpu_model] = per_card

    # Quota deduction = real card-hours × pricing × 80, so how many **real card-hours** the same
    # quota can run depends on the model weight: a 4090 deducts only 35 core-hours per real
    # card-hour and can run 3,700+ hours; an H20 deducts 120 per hour and can run only 1,100.
    # But the ¥ value is constant (¥0.048/core-hour) — a pricier card doesn't make the account
    # more valuable, it just means fewer hours.
    # Keep only models with usage records: templates that list a card never used carry no
    # information from the quota point of view and are just noise (the reference has no such card).
    used_models = {c.gpu_model for c in containers if c.card_hours > 0 or c.core_hours > 0}
    models = []
    for gpu_model, per_card in sorted(
        (kv for kv in by_model.items() if kv[0] in used_models),
        key=lambda kv: core_hours_per_real_hour(kv[1]),
    ):
        rate = core_hours_per_real_hour(per_card)
        real_left = remaining / rate
        models.append(
            {
                "gpu_model": gpu_model,
                "pricing": round(per_card, 4),
                "core_hours_per_real_hour": round(rate, 1),
                "yuan_per_real_hour": round(yuan_per_real_hour(per_card), 2),
                "real_hours_left": round(real_left, 1),
                "days_left": round(real_left / 24, 1),
            }
        )

    # Always use the last 7 days for the daily average: the window may be 30/365 days, and taking
    # the whole-interval average as "per day" would be misleading.
    # Compute the two series separately — the core-hour daily average is the runway denominator,
    # the real-card-hour daily average is the value shown in the UI.
    recent = [v for _, v in series[-7:]]
    burn = sum(recent) / len(recent) if recent else 0.0
    recent_real = [v for _, v in real_series[-7:]]
    burn_real = sum(recent_real) / len(recent_real) if recent_real else 0.0
    runway = remaining / burn if burn > 0 else None

    return UsageReport(
        total_core_hours=total,
        used_core_hours=used,
        remaining_core_hours=remaining,
        series=series,
        containers=containers,
        models=models,
        burn_rate=burn,
        runway_days=runway,
        hours_left=remaining / CORE_HOURS_PER_CARD_HOUR,
        snapshot_at=now,
        model=model,
        real_series=real_series,
        burn_rate_real=burn_real,
    )


def render_text(report: UsageReport, days: int = 30) -> str:
    """Human-readable rendering. Output only data and units; keep basis explanations in --help
    and the docs, not mixed into the results.

    Only one unit is used: **real card-hours** and **¥**. **No bare ``h``** — the platform uses
    "card-hours" as a **weighted** quantity (real card-hours × pricing), while the UI shows
    unweighted real card-hours; a bare ``h`` falls into this ambiguity (on a 4090 the two differ
    by 2.29×). Core-hours (``ch``) are the platform's billing unit and can't be converted into a
    single real card-hour (the same quota runs 3,583 on a 4090 but only 1,568 on an A100), so they
    are kept only in ``--json`` for scripts and never shown in the UI.
    """
    q = report.to_dict()["quota"]
    total_core = q["total_core_hours"]
    remaining = q["remaining_core_hours"]
    ratio = (total_core - remaining) / total_core if total_core else 0.0

    # No placeholder headings like "machine-hour quota" or "snapshot": every line must carry real
    # data; put the fetch time in a trailing parenthesis
    stamp = f"   (as of {report.snapshot_at:%m-%d %H:%M})"
    # Pin down "last 7 days": this is a 7-day average, not the whole-interval average; writing just
    # "daily average" would make it seem there's no window
    burn_yuan = report.burn_rate * YUAN_PER_CORE_HOUR
    # No "can last N more days": a duration is computed under some speed assumption — the same
    # quota yields two contradictory values under "actual speed over the last 7 days" and "run
    # continuously on a dedicated machine". Give runable hours below instead; they carry no
    # assumption. To judge how long it will last, divide runable real card-hours by the 7-day rate
    # — no need for the UI to preset an assumption for the user.
    out = [
        (
            f"  {framed_progress_bar(ratio, 20)} {q['used_percent']}%   "
            f"Total ¥{q['yuan_total']:,.0f}   "
            f"Left ¥{q['yuan_left']:,.0f}{stamp}"
        ),
        f"  Last 7 days {report.burn_rate_real:,.1f} GPU h/day ≈ ¥{burn_yuan:,.0f}/day",
        "",
        "How much quota can run",
    ]
    out += render_table(
        ["Model", "¥/GPU h", "Runable GPU h"],
        [
            [
                m["gpu_model"],
                f"{m['yuan_per_real_hour']:.2f}",
                f"{m['real_hours_left']:,.0f}",
            ]
            for m in report.models
        ],
        aligns=["l", "r", "r"],
    )

    sum_real = sum(v for _, v in report.real_series)
    sum_core = sum(v for _, v in report.series)

    def speed_row(label: str, hours: float, core_hours: float) -> list[str]:
        # ¥/day is converted from core-hours (¥0.048/core-hour, model-independent), not from real
        # card-hours — the latter requires multiplying by each model's own weight, and once a
        # consumption mixes models there is no single unit price.
        return [label, f"{hours:,.1f}", f"{core_hours * YUAN_PER_CORE_HOUR:,.0f}"]

    speed_rows = [
        speed_row("Today", report.real_series[-1][1], report.series[-1][1]),
        speed_row("7-day avg", report.burn_rate_real, report.burn_rate),
    ]
    if days > 7:
        speed_rows.append(speed_row(f"{days}-day avg", sum_real / days, sum_core / days))
    out += ["", "Consumption rate"]
    out += render_table(["Basis", "GPU h/day", "¥/day"], speed_rows, aligns=["l", "r", "r"])

    out += ["", f"Daily consumption · last {days} days · GPU h/day"]
    out += ["  " + row for row in curve(report.real_series)]
    out += ["", f"Daily consumption heatmap · last {days} days · GPU h/day"]
    out += ["  " + row for row in heatmap(report.real_series)]

    running = [c for c in report.containers if c.running]
    if running:
        out += ["", "Running containers"]
        out += render_table(
            ["ID", "Name", "Model", "GPU h", "Est. ¥"],
            [
                [
                    str(c.id),
                    c.name or "-",
                    c.gpu_model,
                    f"{c.real_hours:,.1f}",
                    f"{c.yuan:,.0f}",
                ]
                for c in running
            ],
            aligns=["r", "l", "l", "r", "r"],
        )
    return "\n".join(out)
