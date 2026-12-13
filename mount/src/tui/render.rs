//! Terminal rendering: width conversion, tables, curves, heatmaps, whole-frame assembly.
//!
//! Always use display width (CJK counts as 2 columns), matching Python's static output — both
//! render the same JSON, so the numbers must look identical.

use unicode_width::UnicodeWidthChar;

use super::model::{Day, Report};

/// Full-color palette (256 colors). The reference terminal has a dark background, so brightness is chosen for dark backgrounds.
pub const RESET: &str = "\x1b[0m";
pub const BOLD: &str = "\x1b[1m";
/// Title in warm sand, close to the reference's brand color
pub const TITLE: &str = "\x1b[1;38;5;223m";
/// Table headers / emphasized numbers
pub const ACCENT: &str = "\x1b[1;38;5;117m";
/// Secondary info (units, labels, axes)
pub const DIM: &str = "\x1b[38;5;245m";
/// Secondary values in the grid's right column: one shade dimmer than the primary, visible hierarchy without distraction
pub const DIM_VALUE: &str = "\x1b[38;5;250m";
pub const LABEL: &str = "\x1b[38;5;250m";
pub const VALUE: &str = "\x1b[38;5;255m";
/// Quota bar: green below 50%, amber below 80%, red near the limit
pub const GOOD: &str = "\x1b[38;5;114m";
pub const WARN: &str = "\x1b[38;5;214m";
pub const BAD: &str = "\x1b[38;5;203m";
/// Selected item: blue background, bright text
pub const CHIP_BG: &str = "\x1b[48;5;24m";
/// Highlight background for the selected row in a table
pub const ROW_BG: &str = "\x1b[48;5;236m";

/// Heatmap scale: deep cyan → bright cyan (increasing brightness, all visible on dark backgrounds)
const HEAT_COLORS: [u8; 5] = [23, 30, 37, 44, 51];
const HEAT_CHARS: [char; 5] = ['·', '░', '▒', '▓', '█'];

/// Pick the quota bar color from the usage ratio.
pub fn quota_color(ratio: f64) -> &'static str {
    if ratio >= 0.8 {
        BAD
    } else if ratio >= 0.5 {
        WARN
    } else {
        GOOD
    }
}

/// Same as above, but the **background-color** version (for progress-bar fills).
///
/// The foreground-color version can't color spaces — it must be 48;5, not 38;5.
pub fn quota_bg_color(ratio: f64) -> &'static str {
    if ratio >= 0.8 {
        "\x1b[48;5;203m"
    } else if ratio >= 0.5 {
        "\x1b[48;5;214m"
    } else {
        "\x1b[48;5;114m"
    }
}

/// Block characters for progress bars and curves.
const BAR_BLOCKS: [char; 9] = [' ', '▏', '▎', '▍', '▌', '▋', '▊', '▉', '█'];

const WEEKDAY_ABBR: [&str; 7] = ["Mon", "", "Wed", "", "Fri", "", "Sun"];

/// SGR escape sequences (color/highlight). Skipped entirely during width calculation.
fn skip_sgr(chars: &mut std::str::Chars<'_>) -> bool {
    // The caller already consumed '\x1b'; here we eat "[0-9;?]* + one terminating letter"
    for c in chars.by_ref() {
        if c.is_ascii_alphabetic() || c == '~' {
            return true;
        }
    }
    true
}

/// Display width: CJK counts as 2 columns, **ANSI escapes count as 0**.
///
/// With full color every cell carries escape sequences; measuring directly with `unicode-width` is wrong — the
/// `[1;38;5;223m` would count as 11 columns, throwing off all alignment and click coordinates.
pub fn display_width(s: &str) -> usize {
    let mut w = 0usize;
    let mut it = s.chars();
    while let Some(c) = it.next() {
        if c == '\x1b' {
            skip_sgr(&mut it);
            continue;
        }
        w += c.width().unwrap_or(0);
    }
    w
}

/// Strip ANSI escape sequences, leaving only visible characters. Used when asserting on colored lines.
pub fn strip_ansi(s: &str) -> String {
    let mut out = String::new();
    let mut it = s.chars();
    while let Some(c) = it.next() {
        if c == '\x1b' {
            skip_sgr(&mut it);
        } else {
            out.push(c);
        }
    }
    out
}

/// Take the substring over display columns `[from, to]` (inclusive), preserving escape sequences.
///
/// Hit validation must confirm "column col really is this word", but character indices in a colored line differ from display columns,
/// so we must walk by width.
pub fn slice_cols(s: &str, from: usize, to: usize) -> String {
    let mut out = String::new();
    let mut w = 0usize;
    let mut it = s.chars().peekable();
    while let Some(c) = it.next() {
        if c == '\x1b' {
            out.push(c);
            for n in it.by_ref() {
                out.push(n);
                if n.is_ascii_alphabetic() || n == '~' {
                    break;
                }
            }
            continue;
        }
        let cw = c.width().unwrap_or(0);
        if w >= from && w + cw <= to + 1 {
            out.push(c);
        }
        w += cw;
        if w > to {
            break;
        }
    }
    strip_ansi(&out)
}

/// Truncate by display width, ending with `…` when too long (without splitting CJK cells).
///
/// Escape sequences are preserved; if the cut lands inside a colored span, append a [`RESET`], or the color will leak into
/// the following line.
pub fn truncate(s: &str, width: usize) -> String {
    if width == 0 {
        return String::new();
    }
    if display_width(s) <= width {
        return s.to_string();
    }
    let limit = width - 1;
    let mut out = String::new();
    let mut w = 0usize;
    let mut colored = false;
    let mut chars = s.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '\x1b' {
            colored = true;
            out.push(c);
            for n in chars.by_ref() {
                out.push(n);
                if n.is_ascii_alphabetic() || n == '~' {
                    break;
                }
            }
            continue;
        }
        let cw = c.width().unwrap_or(0);
        if w + cw > limit {
            break;
        }
        out.push(c);
        w += cw;
    }
    out.push('…');
    if colored {
        out.push_str(RESET);
    }
    out
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Align {
    Left,
    Right,
}

/// Pad with spaces to a display width.
pub fn pad(s: &str, width: usize, align: Align) -> String {
    let gap = width.saturating_sub(display_width(s));
    match align {
        Align::Left => format!("{s}{}", " ".repeat(gap)),
        Align::Right => format!("{}{s}", " ".repeat(gap)),
    }
}

/// Quota progress bar: full █ cells + 1/8 horizontal sub-blocks, width shrinks with the terminal.
pub fn progress_bar(ratio: f64, width: usize) -> String {
    let ratio = ratio.clamp(0.0, 1.0);
    let width = width.max(4);
    let whole = (ratio * width as f64) as usize;
    let mut bar = String::new();
    for _ in 0..whole.min(width) {
        bar.push(BAR_BLOCKS[8]);
    }
    if whole < width {
        let frac = ratio * width as f64 - whole as f64;
        bar.push(BAR_BLOCKS[(frac * 8.0) as usize]);
        bar.push_str(&" ".repeat(width - whole - 1));
    }
    bar
}

/// Percentage (the reference top bar shows values like `59.8%`, with one decimal).
pub fn pct(v: f64) -> String {
    format!("{:.1}%", v * 100.0)
}

/// Framed progress bar, filled with **background color** instead of block characters: `[████    ]` → `[■    ]`.
///
/// Filling with block characters has two problems: the ██ foreground clashes with text color and looks dirty on dark backgrounds;
/// and the unfilled part can only be spaces, so the bar has no visible bounds. With background color: the filled part is a solid
/// strip (green/amber/red by ratio), the unfilled part stays transparent (plain spaces), and brackets form the frame.
pub fn framed_progress_bar(ratio: f64, width: usize) -> String {
    let ratio = ratio.clamp(0.0, 1.0);
    let filled = (ratio * width as f64).round() as usize;
    let color = quota_bg_color(ratio);
    format!(
        "[{color}{}{RESET}{}]",
        " ".repeat(filled),
        " ".repeat(width - filled)
    )
}

/// Short number for axis labels: 1234 → 1,234; 12345 → 1.2 ×10k
pub fn humanize(v: f64) -> String {
    if v.abs() >= 10_000.0 {
        format!("{:.1} ×10k", v / 10_000.0)
    } else {
        thousands(v, 0)
    }
}

pub fn thousands(v: f64, decimals: usize) -> String {
    let s = match decimals {
        0 => format!("{v:.0}"),
        1 => format!("{v:.1}"),
        2 => format!("{v:.2}"),
        _ => format!("{v:.3}"),
    };
    // Rust's `{:,.0}` can do this too, but decimals>0 needs manual grouping, so handle it uniformly here.
    let (int, frac) = match s.split_once('.') {
        Some((a, b)) => (a.to_string(), Some(b.to_string())),
        None => (s, None),
    };
    let sign = if int.starts_with('-') { "-" } else { "" };
    let digits: Vec<char> = int.trim_start_matches('-').chars().collect();
    let mut grouped = String::new();
    for (i, c) in digits.iter().enumerate() {
        if i > 0 && (digits.len() - i) % 3 == 0 {
            grouped.push(',');
        }
        grouped.push(*c);
    }
    match frac {
        Some(f) => format!("{sign}{grouped}.{f}"),
        None => format!("{sign}{grouped}"),
    }
}

/// Table with rules: top line, header, separator, data rows, and bottom line are all required.
/// Render a table. Cells in `rows` may carry their own color; `highlight` gives the row to emphasize
/// (the selected model's row), using a background tint rather than reverse video, which smears on dark backgrounds.
pub fn table(
    headers: &[&str],
    rows: &[Vec<String>],
    aligns: &[Align],
    indent: &str,
) -> Vec<String> {
    table_with(headers, rows, aligns, indent, None)
}

pub fn table_with(
    headers: &[&str],
    rows: &[Vec<String>],
    aligns: &[Align],
    indent: &str,
    highlight: Option<usize>,
) -> Vec<String> {
    if rows.is_empty() {
        return Vec::new();
    }
    let cols = headers.len();
    let widths: Vec<usize> = (0..cols)
        .map(|i| {
            let body = rows.iter().map(|r| display_width(&r[i])).max().unwrap_or(0);
            body.max(display_width(headers[i]))
        })
        .collect();

    let line = |cells: &[String], hl: bool| -> String {
        let mut parts = Vec::with_capacity(cols);
        for i in 0..cols {
            let align = aligns.get(i).copied().unwrap_or(Align::Left);
            parts.push(pad(&cells[i], widths[i], align));
        }
        let body = format!("{indent}{}", parts.join("  ").trim_end());
        if hl {
            format!("{ROW_BG}{body}{RESET}")
        } else {
            body
        }
    };
    let head: Vec<String> = headers
        .iter()
        .map(|h| format!("{ACCENT}{h}{RESET}"))
        .collect();

    let span = widths.iter().sum::<usize>() + 2 * (cols - 1);
    let rule = format!("{indent}{DIM}{}{RESET}", "─".repeat(span));
    let mut out = vec![rule.clone(), line(&head, false), rule.clone()];
    for (i, row) in rows.iter().enumerate() {
        out.push(line(row, highlight == Some(i)));
        if i + 1 != rows.len() {
            out.push(rule.clone());
        }
    }
    out.push(rule);
    out
}

/// Fixed size for the curve chart.
///
/// Width used to follow the day count (7d drew 7 columns, 30d drew 30), so the chart jumped when switching ranges;
/// the y-axis tick width also varied with values (`9` vs `1,541`), shifting the whole chart. Both are now pinned:
/// height, plot width, and y-axis slot width are fixed — switching ranges changes only the data shape, not the footprint.
pub const CURVE_H: usize = 8;
pub const CURVE_W: usize = 60;
pub const CURVE_AXIS_W: usize = 7;

/// Resample the series into `n` buckets (each averaged); a bucket's date is its last day.
///
/// When there are more points than columns, resample; don't just drop early days — the 365d view would silently
/// plot only the last 60 days, hiding the "quota being eaten" shape.
fn resample(points: &[(Day, f64)], n: usize) -> Vec<(Day, f64)> {
    if points.len() <= n || n == 0 {
        return points.to_vec();
    }
    let len = points.len();
    (0..n)
        .map(|i| {
            let lo = i * len / n;
            let hi = (((i + 1) * len) / n).max(lo + 1).min(len);
            let slice = &points[lo..hi];
            let avg = slice.iter().map(|(_, v)| v).sum::<f64>() / slice.len() as f64;
            (slice[slice.len() - 1].0, avg)
        })
        .collect()
}

/// Daily-usage curve: fixed plot area + y-axis ticks + top/bottom borders + x-axis dates.
///
/// Curve characters match the reference: vertical `│`, horizontal `─`, corners `╭╮╰╯`, with the peak on the top row.
/// The plot area is fixed at `plot_w` columns and the y-axis at [`CURVE_AXIS_W`] columns; short series are right-aligned
/// (today is always rightmost), so the left border doesn't move when switching ranges.
pub fn curve(points: &[(Day, f64)], plot_w: usize) -> Vec<String> {
    let height = CURVE_H;
    let plot_w = plot_w.max(7);
    if points.is_empty() {
        return Vec::new();
    }
    let sampled = resample(points, plot_w);
    let n = sampled.len();
    let offset = plot_w - n; // right-align, leave blank on the left
    let peak = sampled.iter().map(|(_, v)| *v).fold(0.0f64, f64::max);
    let rows: Vec<usize> = if peak > 0.0 {
        sampled
            .iter()
            .map(|(_, v)| ((1.0 - v / peak) * (height - 1) as f64).round() as usize)
            .collect()
    } else {
        vec![height - 1; n]
    };
    let ticks: Vec<String> = if peak > 0.0 {
        (0..height)
            .map(|r| humanize(peak * (1.0 - r as f64 / (height - 1) as f64)))
            .collect()
    } else {
        vec!["0".to_string(); height]
    };

    let mut grid = vec![vec![' '; n]; height];
    for col in 0..n {
        let row = rows[col];
        let prev = if col == 0 { None } else { Some(rows[col - 1]) };
        let next = if col + 1 == n {
            None
        } else {
            Some(rows[col + 1])
        };
        let mut span: Vec<usize> = prev.iter().chain(next.iter()).copied().collect();
        span.push(row);
        let lo = *span.iter().min().unwrap_or(&row);
        let hi = *span.iter().max().unwrap_or(&row);
        for cell in &mut grid[lo..=hi] {
            cell[col] = '│';
        }
        // smaller row index means a higher value, so next > row means "going down"
        let ch = match (prev, next) {
            (None, None) => '│',
            (None, Some(nx)) => {
                if nx == row {
                    '─'
                } else if nx > row {
                    '╮'
                } else {
                    '╯'
                }
            }
            (Some(pv), None) => {
                if pv == row {
                    '─'
                } else if pv < row {
                    '╰'
                } else {
                    '╭'
                }
            }
            (Some(pv), Some(nx)) if pv == row && nx == row => '─',
            (Some(pv), Some(nx)) if pv == row => {
                if nx > row {
                    '╮'
                } else {
                    '╯'
                }
            }
            (Some(pv), Some(nx)) if nx == row => {
                if pv < row {
                    '╰'
                } else {
                    '╭'
                }
            }
            _ => '│',
        };
        grid[row][col] = ch;
    }

    let gap = " ".repeat(offset);
    let axis_w = CURVE_AXIS_W;
    let mut lines = vec![format!(
        "{DIM}{}┼{gap}{}{RESET}",
        " ".repeat(axis_w),
        "─".repeat(n)
    )];
    for (r, tick) in ticks.iter().enumerate() {
        let (body, color) = if r == height - 1 {
            (format!("{gap}{}", "─".repeat(n)), DIM.to_string())
        } else {
            // brighter closer to the peak within a row: pick color by that row's relative height
            let color = format!("\x1b[38;5;{}m", 80 + (height - r) * 6);
            (
                format!("{gap}{}", grid[r].iter().collect::<String>()),
                color,
            )
        };
        lines.push(format!(
            "{DIM}{}{RESET}┼{color}{body}{RESET}",
            pad(tick, axis_w, Align::Left)
        ));
    }

    // x-axis: place 5 labels evenly across the span actually used by data. Using the full plot width would, after right alignment,
    // crowd several labels into the same small stretch (all reading 09-05); draw fewer if needed, don't overlap into 009-29.
    let mut xaxis = vec![' '; plot_w];
    let mut next_free = 0usize;
    for i in 0..5usize {
        if n < 2 {
            break;
        }
        let idx = i * (n - 1) / 4;
        let col = offset + idx;
        let label = sampled[idx].0.short();
        let w = display_width(&label);
        if col < next_free || col + w > plot_w {
            continue;
        }
        for (k, ch) in label.chars().enumerate() {
            xaxis[col + k] = ch;
        }
        next_free = col + w + 1;
    }
    lines.push(format!(
        "{DIM}{} {}{RESET}",
        " ".repeat(axis_w),
        xaxis.iter().collect::<String>()
    ));
    let last = points[points.len() - 1].1;
    lines.push(format!(
        "{DIM}{}Today {}{RESET}",
        " ".repeat(axis_w + 1 + plot_w - 6),
        thousands(last, 0)
    ));
    lines
}

fn heat_level(value: f64, peak: f64) -> usize {
    if value <= 0.0 || peak <= 0.0 {
        return 0;
    }
    ((value / peak * (HEAT_CHARS.len() - 1) as f64) as usize + 1).min(HEAT_CHARS.len() - 1)
}

fn heat_cell(value: f64, peak: f64) -> String {
    let lvl = heat_level(value, peak);
    format!("\x1b[38;5;{}m{}{RESET}", HEAT_COLORS[lvl], HEAT_CHARS[lvl])
}

/// Week × weekday heatmap: columns = weeks (starting Monday), rows = weekdays, with English month abbreviations on top.
///
/// Layout matches the GitHub contribution graph: label only Mon/Wed/Fri on the left, with a `Less ░▒▓█ More` legend at the bottom.
/// The scale caps at the peak — machine-hour usage often has one large container, and using the mean would flatten everyday usage to one cell.
pub fn heatmap(points: &[(Day, f64)], weeks: Option<usize>) -> Vec<String> {
    if points.is_empty() {
        return Vec::new();
    }
    let peak = points.iter().map(|(_, v)| *v).fold(0.0f64, f64::max);
    let first = points[0].0;
    let last = points[points.len() - 1].0;
    let mut lookup: Vec<(Day, f64)> = points.to_vec();
    lookup.sort_by_key(|(d, _)| *d);

    let mut cols: Vec<Vec<(Day, f64)>> = Vec::new();
    let grid_start = first.add_days(-(first.weekday() as i64));
    let grid_end = last.add_days((6 - last.weekday()) as i64);
    let mut day = grid_start;
    while day <= grid_end {
        let week: Vec<(Day, f64)> = (0..7)
            .map(|i| {
                let d = day.add_days(i);
                let v = lookup
                    .iter()
                    .find(|(k, _)| *k == d)
                    .map_or(0.0, |(_, v)| *v);
                (d, v)
            })
            .collect();
        cols.push(week);
        day = day.add_days(7);
    }
    if let Some(w) = weeks {
        if cols.len() > w {
            cols.drain(..cols.len() - w);
        }
    }

    let gutter = 4;
    // Label a month on the column containing that month's 1st; if no 1st appears in the span, fall back to the first column's data day
    let mut labels: Vec<&str> = cols
        .iter()
        .map(|col| {
            col.iter()
                .find(|(d, _)| d.d == 1)
                .map_or("", |(d, _)| d.month_abbr())
        })
        .collect();
    if labels.iter().all(|l| l.is_empty()) {
        labels[0] = first.month_abbr();
    }
    let mut head = vec![' '; cols.len()];
    let mut last_at: i32 = -3;
    for (i, label) in labels.iter().enumerate() {
        // A label is 3 columns wide with at least 3 columns between labels (or they blur into "AuSep"); skip if it won't fit
        if label.is_empty() || i as i32 - last_at < 3 || i + 3 > cols.len() {
            continue;
        }
        for (k, ch) in label.chars().enumerate() {
            head[i + k] = ch;
        }
        last_at = i as i32;
    }
    let mut lines = vec![format!(
        "{}{}",
        " ".repeat(gutter),
        head.iter().collect::<String>()
    )];
    lines[0] = lines[0].trim_end().to_string();
    for weekday in 0..7 {
        let cells: String = cols.iter().map(|c| heat_cell(c[weekday].1, peak)).collect();
        lines.push(format!(
            "{DIM}{}{RESET}{cells}",
            pad(WEEKDAY_ABBR[weekday], gutter, Align::Left)
        ));
    }
    let ramp: String = HEAT_CHARS[1..]
        .iter()
        .enumerate()
        .map(|(i, c)| format!("\x1b[38;5;{}m{c}{RESET}", HEAT_COLORS[i + 1]))
        .collect();
    lines.push(format!(
        "{DIM}{}Less{ramp}More   {} ≥ {} GPU h{RESET}",
        " ".repeat(gutter + 1),
        HEAT_CHARS[4],
        thousands(peak, 0)
    ));
    lines
}

/// A clickable region. Row numbers are 0-based (same as crossterm mouse coordinates), inclusive range.
#[derive(Debug, Clone, PartialEq)]
pub struct Hit {
    pub row: usize,
    pub col: usize,
    pub col_end: usize,
    pub action: Action,
}

/// Actions triggered by clicks/wheel.
#[derive(Debug, Clone, PartialEq)]
pub enum Action {
    Tab(usize),
    Range(usize),
    /// `0` is "All"; `i` maps to `report.by_model[i - 1]`
    Model(usize),
    /// Click blank space on the range row = cycle to the next range
    CycleRange,
    /// Click blank space on the model row = cycle to the next model
    CycleModel,
    ToggleDetail,
    Refresh,
}

/// A frame: text lines + clickable regions.
#[derive(Debug, Default)]
pub struct Frame {
    pub lines: Vec<String>,
    pub hits: Vec<Hit>,
}

impl Frame {
    /// Hit test: the first action containing the coordinate.
    pub fn hit(&self, col: usize, row: usize) -> Option<&Action> {
        self.hits
            .iter()
            .find(|h| h.row == row && h.col <= col && col <= h.col_end)
            .map(|h| &h.action)
    }
}

/// Assemble several blocks into a frame, dropping the most expendable block first when the frame exceeds terminal height.
///
/// `blocks` is `(optional, lines)`; the bottom shortcut hint is always kept, so it is not subject to trimming.
/// Result of assembly: `lines` is the full frame, `kept` holds the indices of retained blocks in the original `blocks`,
/// and `block_starts[bi]` is the absolute row in the frame of the bi-th retained block's first line.
///
/// Click hit testing needs **absolute row numbers**, and blocks may be trimmed — so return the mapping here,
/// rather than making the rendering side guess offsets (a wrong guess means "click row A, select row B").
#[derive(Debug, Default)]
pub struct Assembled {
    pub lines: Vec<String>,
    pub kept: Vec<usize>,
    pub block_starts: Vec<usize>,
}

/// Assemble several blocks into a frame, dropping the most expendable block first when the frame exceeds terminal height.
///
/// `blocks` is `(optional, lines)`; the bottom shortcut hint is always kept, so it is not subject to trimming.
pub fn assemble(blocks: Vec<(bool, Vec<String>)>, footer: Vec<String>, rows: usize) -> Assembled {
    let optional: Vec<bool> = blocks.iter().map(|(o, _)| *o).collect();
    let mut kept: Vec<(usize, Vec<String>)> = blocks
        .into_iter()
        .enumerate()
        .map(|(i, (_, l))| (i, l))
        .collect();
    let foot_h = footer.len() + 1;
    loop {
        let total: usize = kept.iter().map(|(_, b)| b.len() + 1).sum::<usize>() + foot_h;
        if total <= rows || kept.len() <= 1 {
            break;
        }
        // Find an optional block starting from the end. `kept` carries original indices, so the mapping stays accurate after removal.
        let victim = kept
            .iter()
            .enumerate()
            .rev()
            .find(|(i, (orig, _))| optional[*orig] && *i < kept.len())
            .map(|(i, _)| i);
        match victim {
            Some(pos) => {
                kept.remove(pos);
            }
            None => break,
        }
    }
    let mut out = Assembled::default();
    for (orig, block) in kept {
        out.kept.push(orig);
        out.block_starts.push(out.lines.len());
        out.lines.extend(block);
        out.lines.push(String::new());
    }
    out.lines.extend(footer);
    out
}

/// The only time-related display field in the report: the snapshot time truncated to hour:minute:second.
pub fn snapshot_clock(snapshot_at: &str) -> String {
    // "2026-10-04T18:34:44+08:00" → "18:34:44"
    let t = snapshot_at.split('T').nth(1).unwrap_or("");
    t.chars().take(8).collect()
}

pub fn snapshot_date(snapshot_at: &str) -> String {
    snapshot_at.split('T').next().unwrap_or("").to_string()
}

pub fn summary_line(report: &Report) -> String {
    format!(
        "{TITLE}Quota{RESET}  {DIM}Snapshot {}{RESET}",
        snapshot_clock(&report.snapshot_at)
    )
}

/// Color a value by lower/upper bounds (for quantities like remaining quota, where smaller is more dangerous).
pub fn value_color(v: f64, warn_below: f64, bad_below: f64) -> &'static str {
    if v <= bad_below {
        BAD
    } else if v <= warn_below {
        WARN
    } else {
        VALUE
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn day(s: &str) -> Day {
        Day::parse(s).unwrap()
    }

    #[test]
    fn width_is_measured_in_display_columns() {
        assert_eq!(display_width("4090"), 4);
        assert_eq!(display_width("Model"), 5);
        assert_eq!(display_width("Core hours"), 10);
        assert_eq!(
            display_width("\x1b[1mhours\x1b[0m"),
            5,
            "escape sequences take no columns"
        );
    }

    #[test]
    fn truncate_appends_ellipsis() {
        // "…" itself takes 1 column, so 4 columns fit only 3 ASCII chars plus the ellipsis
        assert_eq!(truncate("abcdef", 4), "abc…");
        assert_eq!(truncate("abcdef", 5), "abcd…");
        assert_eq!(truncate("abc", 10), "abc");
        assert_eq!(truncate("ab", 0), "");
    }

    #[test]
    fn truncating_colored_line_appends_reset() {
        let s = format!("{VALUE}Core hours{RESET} left");
        let cut = truncate(&s, 6);
        assert!(
            cut.ends_with(RESET),
            "must reset after cutting, or color leaks to the next line: {cut:?}"
        );
        assert!(display_width(&cut) <= 6);
    }

    #[test]
    fn strip_ansi_leaves_only_visible_chars() {
        assert_eq!(strip_ansi("\x1b[1;38;5;223mhours\x1b[0m"), "hours");
    }

    #[test]
    fn slice_substring_by_display_columns() {
        let s = format!("  {LABEL}Hardcore{RESET} {LABEL}30d{RESET}");
        assert_eq!(slice_cols(&s, 2, 9), "Hardcore");
        assert_eq!(slice_cols(&s, 0, 1), "  ");
    }

    #[test]
    fn pad_uses_display_width() {
        assert_eq!(display_width(&pad("Model", 10, Align::Left)), 10);
        assert_eq!(pad("4090", 8, Align::Right), "    4090");
    }

    #[test]
    fn thousands_separator() {
        assert_eq!(thousands(1234567.0, 0), "1,234,567");
        assert_eq!(thousands(-1234.5, 1), "-1,234.5");
        assert_eq!(thousands(999.0, 0), "999");
        assert_eq!(thousands(12345.6, 2), "12,345.60");
    }

    #[test]
    fn short_number_uses_ten_thousand_abbrev() {
        assert_eq!(humanize(1234.0), "1,234");
        assert_eq!(humanize(12345.0), "1.2 ×10k");
    }

    #[test]
    fn progress_bar_follows_ratio() {
        assert_eq!(display_width(&progress_bar(0.5, 10)), 10);
        assert_eq!(progress_bar(0.0, 4), "    ");
        assert_eq!(progress_bar(1.0, 4), "████");
        assert_eq!(
            display_width(&progress_bar(2.0, 6)),
            6,
            "out-of-range value clamped to full"
        );
    }

    #[test]
    fn framed_bar_uses_background_color_fill() {
        let bar = framed_progress_bar(0.5, 8);
        assert!(bar.starts_with('[') && bar.ends_with(']'));
        // The filled part is "spaces with a background color", not block characters
        assert!(
            bar.contains("\u{1b}[48"),
            "fill must use background color: {bar:?}"
        );
        assert!(!bar.contains('█'), "no block characters: {bar:?}");
        assert_eq!(display_width(&bar), 10, "inner width is fixed");
    }

    #[test]
    fn framed_bar_unfilled_part_is_transparent() {
        let bar = framed_progress_bar(0.25, 8);
        let inner = &bar[1..bar.len() - 1];
        // half background-colored spaces, half plain spaces
        assert!(
            inner.ends_with("    "),
            "unfilled part stays transparent: {inner:?}"
        );
    }

    #[test]
    fn table_has_all_rules() {
        let rows = vec![vec!["4090".to_string(), "35".to_string()]];
        let t = table(
            &["Model", "Core h/h"],
            &rows,
            &[Align::Left, Align::Right],
            "  ",
        );
        let rule = |i: usize| strip_ansi(&t[i]).starts_with("  ─");
        assert!(rule(0), "top rule");
        assert!(rule(2), "header separator");
        assert!(rule(t.len() - 1), "bottom rule");
        // The header is colored; escapes must not be counted when measuring width
        // Column widths use display width: "Model" is 5 columns, matching "4090" is 4, so the column gap keeps them apart
        assert_eq!(strip_ansi(&t[1]).trim_end(), "  Model  Core h/h");
        assert!(t[1].contains('\x1b'), "header is colored");
    }

    #[test]
    fn empty_table_renders_nothing() {
        assert!(table(&["a"], &[], &[Align::Left], "  ").is_empty());
    }

    #[test]
    fn curve_peak_is_on_top_row() {
        let pts = vec![(day("2026-09-28"), 10.0), (day("2026-09-29"), 100.0)];
        let lines = curve(&pts, CURVE_W);
        assert!(strip_ansi(&lines[0]).contains('┼'), "has a top border");
        // The peak is the last column, so row 1 (below the top line) must have a stroke, or the top is missing a piece
        let top = strip_ansi(&lines[1]);
        assert!(
            top.ends_with(['╭', '│', '╮', '╯', '─', '╰']),
            "peak column top row is empty: {top:?}"
        );
        assert!(top.starts_with("100"), "top tick = peak: {top:?}");
        assert!(strip_ansi(&lines[CURVE_H]).starts_with('0'));
        assert!(strip_ansi(lines.last().unwrap()).contains("Today 100"));
        assert_eq!(
            lines.len(),
            CURVE_H + 3,
            "8-row plot + top line + x-axis + Today"
        );
    }

    #[test]
    fn curve_rows_have_equal_width() {
        let pts: Vec<(Day, f64)> = (0..30)
            .map(|i| (day("2026-09-01").add_days(i), (i * 37 % 91) as f64))
            .collect();
        let lines = curve(&pts, CURVE_W);
        let w = display_width(&strip_ansi(&lines[0]));
        // The last line is the right-side "Today N" label, which is shorter and excluded from the equal-width check
        for l in &lines[..lines.len() - 1] {
            assert_eq!(display_width(&strip_ansi(l)), w, "row widths differ: {l:?}");
        }
        assert_eq!(w, CURVE_AXIS_W + 1 + CURVE_W, "plot width is fixed");
    }

    #[test]
    fn curve_size_independent_of_day_count() {
        // Regression: width used to follow the day count (7d drew 7 columns), so the chart jumped when switching ranges
        let w = |n: i64| {
            let pts: Vec<(Day, f64)> = (0..n)
                .map(|i| (day("2026-01-01").add_days(i), (i % 17) as f64))
                .collect();
            display_width(&strip_ansi(&curve(&pts, CURVE_W)[1]))
        };
        assert_eq!(w(7), w(30), "7d and 30d plot widths differ");
        assert_eq!(w(30), w(90));
        assert_eq!(w(90), w(365));
    }

    #[test]
    fn resample_when_more_points_than_columns() {
        let pts: Vec<(Day, f64)> = (0..365)
            .map(|i| (day("2026-01-01").add_days(i), 10.0))
            .collect();
        let sampled = resample(&pts, CURVE_W);
        assert_eq!(sampled.len(), CURVE_W);
        // Buckets are averages, so each bucket equals 10 (the total shows up as bucket count × average)
        assert!(sampled.iter().all(|(_, v)| (v - 10.0).abs() < 1e-9));
        assert!(
            sampled.windows(2).all(|w| w[0].0 < w[1].0),
            "dates increase monotonically"
        );
    }

    #[test]
    fn short_series_right_aligned() {
        // "Today" is always rightmost, so the left border doesn't move when switching ranges
        let pts: Vec<(Day, f64)> = (0..7)
            .map(|i| (day("2026-01-01").add_days(i), i as f64))
            .collect();
        let lines = curve(&pts, CURVE_W);
        assert!(
            strip_ansi(lines.last().unwrap())
                .trim_end()
                .ends_with("Today 6")
        );
        // The solid baseline occupies only the last 7 columns (= number of points), with blank space before it, but the plot width is fixed
        let base = strip_ansi(&lines[CURVE_H]);
        let plot = base.split_once('┼').unwrap().1;
        assert_eq!(
            display_width(plot),
            CURVE_W,
            "plot has fixed width: {plot:?}"
        );
        assert_eq!(
            display_width(plot.trim_start_matches(' ')),
            7,
            "solid segment = number of points"
        );
    }

    #[test]
    fn y_axis_slot_width_fixed() {
        let small = vec![(day("2026-01-01"), 9.0)];
        let big = vec![(day("2026-01-01"), 1541.0)];
        let a = strip_ansi(&curve(&small, CURVE_W)[1]);
        let b = strip_ansi(&curve(&big, CURVE_W)[1]);
        assert_eq!(
            a.find('┼'),
            b.find('┼'),
            "y-axis width changed, shifting the whole chart: {a:?} / {b:?}"
        );
    }

    #[test]
    fn x_axis_labels_do_not_overlap() {
        let pts: Vec<(Day, f64)> = (0..7)
            .map(|i| (day("2026-01-01").add_days(i), i as f64))
            .collect();
        let lines = curve(&pts, CURVE_W);
        // The x-axis row has no ┼; it is y-axis slot width + one blank column + label area
        let axis = strip_ansi(&lines[CURVE_H + 1]);
        let plot = &axis[CURVE_AXIS_W + 1..];
        // Each date label is 5 characters with at least 1 blank column between; overlap would produce a 6-character date block
        assert!(!plot.contains("009"), "labels overlap: {plot:?}");
    }

    #[test]
    fn all_zero_curve_does_not_panic() {
        let pts = vec![(day("2026-09-28"), 0.0), (day("2026-09-29"), 0.0)];
        assert!(!curve(&pts, 8).is_empty());
    }

    #[test]
    fn empty_curve_returns_empty() {
        assert!(curve(&[], 8).is_empty());
    }

    #[test]
    fn heatmap_week_columns_align_with_weekdays() {
        // 2026-10-04 is a Sunday, so pad back to Monday 2026-09-28
        let pts = vec![(day("2026-10-04"), 5.0), (day("2026-10-05"), 9.0)];
        let lines = heatmap(&pts, None);
        let mon = strip_ansi(&lines[1]);
        assert!(mon.starts_with("Mon"), "first row is Monday: {mon:?}");
        assert!(lines[1].contains('\x1b'), "has color");
        assert!(
            strip_ansi(lines.last().unwrap()).contains("Less"),
            "has a legend"
        );
        // Padded cells are empty dots '·'; Monday's cell holds real data
        let filled = mon
            .chars()
            .filter(|c| HEAT_CHARS.contains(c) && *c != '·')
            .count();
        assert_eq!(filled, 1, "{mon:?}");
    }

    #[test]
    fn heatmap_trimmed_to_week_count() {
        let pts: Vec<(Day, f64)> = (0..60)
            .map(|i| (day("2026-08-01").add_days(i), i as f64))
            .collect();
        let lines = heatmap(&pts, Some(3));
        assert_eq!(
            lines.len(),
            1 + 7 + 1,
            "month row + 7 weekday rows + legend"
        );
        let cols = strip_ansi(&lines[1])
            .chars()
            .filter(|c| HEAT_CHARS.contains(c))
            .count();
        assert_eq!(cols, 3, "keep only 3 weeks");
    }

    #[test]
    fn heatmap_scale_increases_with_value() {
        let pts = vec![
            (day("2026-10-05"), 1.0),
            (day("2026-10-06"), 50.0),
            (day("2026-10-07"), 100.0),
        ];
        let lines = heatmap(&pts, None);
        let grid: String = lines[1..8].iter().map(|l| strip_ansi(l)).collect();
        // '·' is a zero/padded cell, not data
        let marks: Vec<char> = grid
            .chars()
            .filter(|c| HEAT_CHARS.contains(c) && *c != '·')
            .collect();
        assert_eq!(marks.len(), 3, "{grid:?}");
        // Compare by scale index: character code order is unrelated to "fullness" ('█' has a smaller codepoint than '░')
        let idx: Vec<usize> = marks
            .iter()
            .map(|c| HEAT_CHARS.iter().position(|h| h == c).unwrap())
            .collect();
        assert!(
            idx[0] < idx[1] && idx[1] < idx[2],
            "larger value means fuller cell: {marks:?}"
        );
    }

    #[test]
    fn hit_test_returns_first_containing_coordinate() {
        let f = Frame {
            lines: vec![],
            hits: vec![Hit {
                row: 1,
                col: 5,
                col_end: 9,
                action: Action::Tab(1),
            }],
        };
        assert_eq!(f.hit(5, 1), Some(&Action::Tab(1)));
        assert_eq!(f.hit(9, 1), Some(&Action::Tab(1)));
        assert_eq!(f.hit(10, 1), None);
        assert_eq!(f.hit(5, 0), None);
    }

    #[test]
    fn assembly_drops_optional_blocks_when_too_tall() {
        let blocks = vec![
            (false, vec!["required".to_string()]),
            (true, vec!["optional1".to_string()]),
            (true, vec!["optional2".to_string()]),
        ];
        let out = assemble(blocks, vec!["hint".to_string()], 6);
        assert!(out.lines.contains(&"required".to_string()));
        assert!(
            out.lines.contains(&"optional1".to_string()),
            "6 rows fit the first two blocks"
        );
        assert!(
            !out.lines.contains(&"optional2".to_string()),
            "drop from the last block first"
        );
        assert_eq!(out.lines.last().unwrap(), "hint");
        assert_eq!(out.kept, vec![0, 1], "original indices of retained blocks");
        assert_eq!(
            out.block_starts,
            vec![0, 2],
            "absolute row of each block's first line"
        );

        let blocks = vec![
            (false, vec!["required".to_string()]),
            (true, vec!["optional1".to_string()]),
            (true, vec!["optional2".to_string()]),
        ];
        let out = assemble(blocks, vec!["hint".to_string()], 4);
        assert!(
            out.lines.contains(&"required".to_string()),
            "required blocks are always kept"
        );
        assert!(!out.lines.contains(&"optional1".to_string()));
        assert_eq!(out.kept, vec![0]);
    }

    #[test]
    fn assembly_keeps_all_blocks_when_height_suffices() {
        let blocks = vec![
            (false, vec!["a".to_string()]),
            (true, vec!["b".to_string()]),
        ];
        let out = assemble(blocks, vec!["hint".to_string()], 40);
        assert!(out.lines.contains(&"b".to_string()));
        assert_eq!(out.kept, vec![0, 1]);
    }

    #[test]
    fn snapshot_clock_extraction() {
        assert_eq!(snapshot_clock("2026-10-04T18:34:44+08:00"), "18:34:44");
        assert_eq!(snapshot_date("2026-10-04T18:34:44+08:00"), "2026-10-04");
    }
}
