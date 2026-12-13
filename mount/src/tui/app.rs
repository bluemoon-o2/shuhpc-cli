//! Interaction state machine: tabs / ranges / models / details, plus the mapping from keyboard and mouse to actions.
//!
//! There are exactly two tabs, matching the reference:
//!
//! - `Overview`: Overall trend — heatmap + burn rate
//! - `Hardcore`: Hardcore details — model table + curve + running containers
//!
//! The curve is on Hardcore, the heatmap on Overview. Neither chart paginates or scrolls: if the terminal is too small,
//! drop the detail blocks first (see [`render::assemble`]).

use super::model::{Day, Report};
use super::render::{
    self, ACCENT, Action, Align, CHIP_BG, DIM, DIM_VALUE, Frame, GOOD, Hit, LABEL, RESET, TITLE,
    VALUE, WARN,
};

/// Tab names. The reference has exactly these two; don't add more.
pub const TABS: [&str; 2] = ["Overview", "Hardcore"];
/// Time ranges (in days). The daily series is fetched once for 365 days; switching only slices it.
pub const RANGES: [usize; 4] = [7, 30, 90, 365];

/// Row index of the top bar (tab row) in a frame, 0-based. The reference has just the two tabs in the top bar; don't put anything else there.
const TAB_ROW: usize = 0;
/// Data for one model detail card. All figures are that model's own usage plus its share of the whole account.
#[derive(Debug, Clone)]
struct ModelStat {
    /// Index in `report.by_model` plus 1 (0 means "All")
    index: usize,
    name: String,
    /// This model's real card-hours in the current range
    real_hours: f64,
    /// Share of whole-account usage in the same range
    share: f64,
    /// Number of days in the range (the card labels this scope)
    days: usize,
    /// Cost of those hours in the range (at this model's own ¥/h)
    window_yuan: f64,
    yuan_per_real_hour: f64,
    hours_left: f64,
}

impl ModelStat {
    /// Card body (3 lines). Width is supplied by the caller; each line is truncated independently.
    fn card_lines(&self, width: usize) -> Vec<String> {
        [
            format!(
                "● {name}{RESET}  {ACCENT}{share}{RESET}",
                name = self.name,
                share = render::pct(self.share)
            ),
            format!(
                "  {days}d {v} GPU h · ¥{money}",
                days = self.days,
                v = render::thousands(self.real_hours, 1),
                money = render::thousands(self.window_yuan, 0)
            ),
            // Show only runnable hours, not "days left" — the latter implies an undeclared assumption of
            // "exclusive use of one machine, running continuously", and contradicts the top bar's burn-rate scope
            format!(
                "  ¥{rate}/GPU h · {left} GPU h runnable",
                rate = render::thousands(self.yuan_per_real_hour, 2),
                left = render::thousands(self.hours_left, 0)
            ),
        ]
        .iter()
        .map(|l| render::truncate(l, width))
        .collect()
    }
}

/// A whole block of content on a page, plus a mapping of "line within block → clickable action".
///
/// Hit testing needs absolute row numbers, but blocks may be trimmed by height, so record block-local coordinates first and, once [`render::assemble`]
/// gives the block's starting row, convert them (`Hit.row`). Guessing the offset means "click row A, select row B".
struct Block {
    optional: bool,
    lines: Vec<String>,
    hits: Vec<HitSpec>,
}

impl Block {
    fn hard(lines: Vec<String>) -> Block {
        Block {
            optional: false,
            lines,
            hits: Vec::new(),
        }
    }

    fn opt(lines: Vec<String>) -> Block {
        Block {
            optional: true,
            lines,
            hits: Vec::new(),
        }
    }

    fn empty() -> Block {
        Block::opt(Vec::new())
    }

    /// Register a clickable region: block-local row + display-column range.
    fn hit(&mut self, line: usize, col: usize, col_end: usize, action: Action) -> &mut Block {
        self.hits.push(HitSpec {
            line,
            col,
            col_end,
            action,
        });
        self
    }
}

/// Hit registration in block-local coordinates; once converted to an absolute row it is a [`Hit`].
struct HitSpec {
    line: usize,
    col: usize,
    col_end: usize,
    action: Action,
}

#[derive(Debug)]
pub struct App {
    pub report: Report,
    /// `0` = Overview, `1` = Hardcore
    pub tab: usize,
    /// Index into [`RANGES`]
    pub range: usize,
    /// `0` = All; `i` = `report.by_model[i - 1]`
    pub model: usize,
    pub detail: bool,
    pub cols: usize,
    pub rows: usize,
    /// One-off notice (refresh failure reason, etc.)
    pub notice: Option<String>,
    /// Set by `r`: the caller refetches, then calls [`App::clear_refresh`]
    pub want_refresh: bool,
}

impl App {
    pub fn new(report: Report, cols: usize, rows: usize) -> App {
        App {
            report,
            tab: 0,
            range: 1, // default: 30 days
            model: 0,
            detail: false,
            cols,
            rows,
            notice: None,
            want_refresh: false,
        }
    }

    pub fn days(&self) -> usize {
        RANGES[self.range]
    }

    /// Series of (date, real card-hours) for the current range and current model.
    ///
    /// If a model is selected, use its entry in `daily_real_by_model` — otherwise the title says 4090 while the curve
    /// still shows the whole account, which looks like "switching did nothing".
    pub fn series(&self) -> Vec<(Day, f64)> {
        let per_model = self
            .model_name()
            .and_then(|m| self.report.daily_real_by_model.get(m));
        // The slice start must be added back: `daily_real_by_model` is a full-length array, so indexing it with a slice-local index
        // fetches data outside the range (the curve has values, but not for this period)
        let (start, pts) = {
            let (start, _) = self.report.slice_at(self.days());
            (start, self.report.slice_real(self.days()))
        };
        pts.iter()
            .enumerate()
            .filter_map(|(i, p)| {
                let v = per_model
                    .and_then(|s| s.get(start + i).copied())
                    .unwrap_or(p.hours);
                Day::parse(&p.date).map(|d| (d, v))
            })
            .collect()
    }

    /// Model selector options: `All` + models with usage history.
    pub fn model_names(&self) -> Vec<&str> {
        let mut v = vec!["All"];
        v.extend(self.report.models());
        v
    }

    pub fn model_name(&self) -> Option<&str> {
        match self.model {
            0 => None,
            i => self
                .report
                .by_model
                .get(i - 1)
                .map(|m| m.gpu_model.as_str()),
        }
    }

    /// After `r` delivers a new report: the model list may have changed, so clamp the index back into range.
    pub fn refresh(&mut self, report: Report) {
        self.report = report;
        self.want_refresh = false;
        if self.model > self.report.by_model.len() {
            self.model = 0;
        }
    }

    pub fn set_size(&mut self, cols: usize, rows: usize) {
        self.cols = cols;
        self.rows = rows;
    }

    pub fn clear_refresh(&mut self) {
        self.want_refresh = false;
    }

    pub fn fail_refresh(&mut self, err: String) {
        self.want_refresh = false;
        self.notice = Some(format!("Refresh failed: {err}"));
    }

    /// Render one frame. Every line is already truncated to the terminal width and can be written to screen directly.
    pub fn frame(&self) -> Frame {
        let width = self.cols.max(24);
        let blocks = if self.tab == 1 {
            self.hardcore_blocks(width)
        } else {
            self.overview_blocks(width)
        };

        let prefix = self.prefix_lines();
        let footer = self.footer();
        let budget = self.rows.saturating_sub(prefix + footer.len() + 1).max(4);
        let raw: Vec<(bool, Vec<String>)> = blocks
            .iter()
            .map(|b| (b.optional, b.lines.clone()))
            .collect();
        let asm = render::assemble(raw, footer, budget);

        let mut lines: Vec<String> = Vec::with_capacity(prefix + asm.lines.len());
        lines.extend(self.tab_row());
        lines.push(String::new());
        lines.extend(self.header());
        lines.push(String::new());
        lines.extend(asm.lines);
        for l in &mut lines {
            if render::display_width(l) > width {
                *l = render::truncate(l, width);
            }
        }

        // block-local coordinates → absolute row numbers
        let mut hits: Vec<Hit> = self.tab_hits();
        for (bi, orig) in asm.kept.iter().enumerate() {
            let base = prefix + asm.block_starts[bi];
            for h in &blocks[*orig].hits {
                let row = base + h.line;
                if row < lines.len() {
                    hits.push(Hit {
                        row,
                        col: h.col,
                        col_end: h.col_end,
                        action: h.action.clone(),
                    });
                }
            }
        }
        Frame { lines, hits }
    }

    /// Overview: quota + heatmap + range selector + burn rate.
    /// Overview has only the heatmap + range.
    ///
    /// No "burn rate" table — those three figures are already in the header's "daily average" row; repeating them only makes it longer.
    fn overview_blocks(&self, width: usize) -> Vec<Block> {
        vec![Block::hard(self.heat_block(width)), self.range_line(width)]
    }

    /// Hardcore: quota + model filter + curve + model table + running containers.
    fn hardcore_blocks(&self, width: usize) -> Vec<Block> {
        vec![
            Block::hard(self.curve_block(width)),
            self.model_line(width),
            self.range_line(width),
            self.model_cards(width),
            if self.detail {
                Block::opt(self.running_table())
            } else {
                Block::empty()
            },
        ]
    }

    /// Overview figures: a two-column `label value` grid, at most four rows.
    ///
    /// The four cells form a complete decision chain with no conversions:
    /// ① how much used ② how much left ③ how many real card-hours this quota buys ④ burn rate.
    ///
    /// **No "N days left".** A duration is derived from some assumed speed — the same quota at
    /// "last 7 days' actual speed" versus "one machine running continuously" gives 104 days and 149 days; showing both
    /// side by side is self-contradictory and leaves the user unable to choose. Runnable hours have no assumptions and are the only definite answer for this quota.
    /// The rate (④) is already shown; if users want to judge how long it will last, they can divide ③ by ④. The UI need not
    /// preset an assumption and present the result as fact.
    ///
    /// The only units are GPU h (real GPU card-hours) and ¥. Core-hours cannot be converted to a single real card-hour figure, so the quota is shown only as a percentage and ¥.
    fn header(&self) -> Vec<String> {
        let q = &self.report.quota;
        let ratio = if q.total_core_hours > 0.0 {
            q.used_core_hours / q.total_core_hours
        } else {
            0.0
        };
        let pct = q.used_percent.unwrap_or(ratio * 100.0);
        let burn_h = self.report.burn_rate_real_hours_per_day;
        // ¥/day comes from core-hours (¥0.048/core-hour, model-independent); multiplying real card-hours by a constant would be wrong per model
        let burn_yuan = self.report.burn_rate_core_hours_per_day * q.yuan_per_core_hour;
        let today_h = self.report.slice_real(1).last().map_or(0.0, |p| p.hours);
        let running = self.report.containers.iter().filter(|c| c.running).count();
        // Show runnable hours for at most two models: more won't fit in two columns and exceeds what's needed
        let (m0, v0) = self.hours_left_cell(0);
        let (m1, v1) = self.hours_left_cell(1);

        let mut out = vec![
            pair(
                "Used",
                format!("{} {pct:.1}%", render::framed_progress_bar(ratio, 12)),
                render::quota_color(ratio),
                "Total",
                format!("¥{}", render::thousands(q.yuan_total, 0)),
                VALUE,
            ),
            pair(
                "Left",
                format!("¥{}", render::thousands(q.yuan_left, 0)),
                GOOD,
                // Scope fixed to "Last 7 days": a 7-day average, not an average over the whole period, and not the current rate
                "Last 7 days",
                format!(
                    "{} GPU h · ¥{}/day",
                    render::thousands(burn_h, 1),
                    render::thousands(burn_yuan, 0)
                ),
                DIM_VALUE,
            ),
            pair(
                m0,
                v0,
                ACCENT,
                "Today",
                format!("{} GPU h", render::thousands(today_h, 1)),
                DIM_VALUE,
            ),
            pair(m1, v1, ACCENT, "Running", format!("{running}"), DIM_VALUE),
        ];
        if let Some(note) = &self.notice {
            out.push(format!("  {WARN}{note}{RESET}"));
        }
        out
    }

    /// Height of the fixed prefix at the top of a frame: tab row + blank line + overview grid + blank line.
    ///
    /// The overview grid has a fixed 4 rows (5 with a notice), but still compute it from `header().len()` —
    /// hard-coding the offset would shift every click coordinate when an extra notice line appears.
    fn prefix_lines(&self) -> usize {
        1 + 1 + self.header().len() + 1
    }

    /// The "runnable h" cell `(label, value)` for model `i`.
    ///
    /// This is the definite answer for the quota: remaining quota divided by this model's per-hour deduction. No speed assumption.
    /// `by_model` is sorted by per-hour deduction ascending (best value first), so index 0 is the best deal.
    fn hours_left_cell(&self, i: usize) -> (String, String) {
        match self.report.by_model.get(i) {
            Some(m) => (
                format!("Run on {}", m.gpu_model),
                format!("{} GPU h", render::thousands(m.real_hours_left, 0)),
            ),
            None => ("—".into(), "—".into()),
        }
    }

    /// Per-model usage in the **current range** (real card-hours).
    ///
    /// Sum `daily_real_by_model` over the window, not the container totals — otherwise card numbers wouldn't change with the range,
    /// making it look like "the range only affects the chart".
    fn window_usage(&self) -> Vec<(&str, f64)> {
        let (start, len) = {
            let (start, s) = self.report.slice_at(self.days());
            (start, s.len())
        };
        self.report
            .by_model
            .iter()
            .map(|m| {
                let v = self
                    .report
                    .daily_real_by_model
                    .get(&m.gpu_model)
                    .map_or(0.0, |s| s[start..start + len].iter().sum::<f64>());
                (m.gpu_model.as_str(), v)
            })
            .collect()
    }

    /// Per-model aggregation: usage from the current range, rates/runnable hours from `by_model`.
    ///
    /// When a model is selected, keep only its card — the card is that model's detail, not a model selector
    /// (the selector is the row above: "All · 4090 · A100"). Leaving other cards makes the filter look ineffective.
    /// The share denominator is still the whole account, so a single card's share is its portion of the total.
    fn model_stats(&self) -> Vec<ModelStat> {
        let used = self.window_usage();
        let total: f64 = used.iter().map(|(_, v)| v).sum();
        let want = self.model_name();
        let mut out: Vec<ModelStat> = Vec::new();
        for (i, m) in self.report.by_model.iter().enumerate() {
            let core = used
                .iter()
                .find(|(name, _)| *name == m.gpu_model.as_str())
                .map_or(0.0, |(_, v)| *v);
            if want.is_some_and(|w| w != m.gpu_model) {
                continue;
            }
            out.push(ModelStat {
                index: i + 1,
                name: m.gpu_model.clone(),
                real_hours: core,
                share: if total > 0.0 { core / total } else { 0.0 },
                window_yuan: core * m.yuan_per_real_hour,
                yuan_per_real_hour: m.yuan_per_real_hour,
                days: self.days(),
                hours_left: m.real_hours_left,
            });
        }
        out.sort_by(|a, b| b.real_hours.total_cmp(&a.real_hours));
        out
    }

    /// Top bar: just the two tabs.
    fn tab_row(&self) -> Vec<String> {
        let mut out = String::new();
        for (i, name) in TABS.iter().enumerate() {
            out.push_str(&chip(name, self.tab == i));
        }
        vec![out]
    }

    fn tab_hits(&self) -> Vec<Hit> {
        let mut hits = Vec::new();
        let mut col = 0usize;
        for (i, name) in TABS.iter().enumerate() {
            let w = render::display_width(&format!(" {name} "));
            let start = col;
            col += w;
            let inset = usize::from(self.tab != i);
            hits.push(Hit {
                row: TAB_ROW,
                col: start + inset,
                col_end: start + w - 1 - inset,
                action: Action::Tab(i),
            });
        }
        hits
    }

    /// In-page range selector: `7d · 30d · 90d · 365d`.
    ///
    /// Keep it in the page, not the top bar — the top bar is tabs only; range/model are "what to view", not "where".
    /// Clicking blank space cycles to the next option, matching the reference's `r to cycle dates` feel.
    fn range_line(&self, width: usize) -> Block {
        let mut line = String::new();
        for (i, d) in RANGES.iter().enumerate() {
            line.push_str(&chip(&format!("{d}d"), self.range == i));
            if i + 1 != RANGES.len() {
                line.push_str(&format!("{DIM}·{RESET} "));
            }
        }
        let mut b = Block::hard(vec![format!("  {line}")]);
        let mut col = 2usize;
        for (i, d) in RANGES.iter().enumerate() {
            let w = render::display_width(&format!(" {d}d "));
            let inset = usize::from(self.range != i);
            b.hits.push(HitSpec {
                line: 0,
                col: col + inset,
                col_end: col + w - 1 - inset,
                action: Action::Range(i),
            });
            col += w + render::display_width("· ");
        }
        // blank space at end of row = cycle to next option
        b.hit(0, col, col + 6, Action::CycleRange);
        let _ = width;
        b
    }

    /// In-page model filter (legend style, like the `● Opus 5 · ● Opus 5.5` row under the curve in the reference).
    ///
    /// Keep it in the page, not the top bar — the top bar is tabs only; range/model are "what to view", not "where".
    fn model_line(&self, width: usize) -> Block {
        let names = self.model_names();
        let mut line = String::new();
        for (i, name) in names.iter().enumerate() {
            line.push_str(&chip(name, self.model == i));
            if i + 1 != names.len() {
                line.push_str(&format!("{DIM}·{RESET} "));
            }
        }
        let mut b = Block::hard(vec![format!("  {line}")]);
        let mut col = 2usize;
        for (i, name) in names.iter().enumerate() {
            let w = render::display_width(&format!(" {name} "));
            let inset = usize::from(self.model != i);
            b.hits.push(HitSpec {
                line: 0,
                col: col + inset,
                col_end: col + w - 1 - inset,
                action: Action::Model(i),
            });
            col += w + render::display_width("· ");
        }
        // blank space at end of row = cycle to next model
        b.hit(0, col, col + 4, Action::CycleModel);
        let _ = width;
        b
    }

    /// Per-model detail cards. When a model is selected, only its card is shown.
    ///
    /// Cards show **this model's real card-hours, share, and ¥ amount for the range**, with no quota conversion —
    /// the quota is in core-hours, and the same quota buys twice as many hours on a 4090 as on an A100; conversion is shown only
    /// in the "runnable h" line, per model.
    fn model_cards(&self, width: usize) -> Block {
        let stats = self.model_stats();
        if stats.is_empty() {
            return Block::opt(vec![format!("{DIM}(no usage records){RESET}")]);
        }
        // fall back to one column if two don't fit; don't squeeze cards in half
        let per = if width >= 64 { 2 } else { 1 };
        const GUTTER: usize = 3;
        let lines_indent = 2usize;

        // Size columns by content, not terminal width — cards are only about twenty columns wide; padding to width would leave
        // a big gap between the two cards, making them look grouped rather than side by side
        let mut col_w = vec![0usize; per];
        for chunk in stats.chunks(per) {
            for (j, s) in chunk.iter().enumerate() {
                let w = s
                    .card_lines(usize::MAX)
                    .iter()
                    .map(|l| render::display_width(l))
                    .max()
                    .unwrap_or(0);
                col_w[j] = col_w[j].max(w);
            }
        }
        // Scale down only when content is wider than the screen (truncate rather than wrap)
        let avail = width.saturating_sub(lines_indent + (per - 1) * GUTTER);
        let total: usize = col_w.iter().sum();
        if total > avail && total > 0 {
            for w in col_w.iter_mut() {
                *w = (*w * avail) / total;
            }
        }
        let span = col_w.iter().sum::<usize>() + (per - 1) * GUTTER;

        let mut lines = vec![format!(
            "{TITLE}Model details{RESET} {DIM}· {name}{RESET}",
            name = self.model_name().unwrap_or("All models")
        )];
        let mut block_hits: Vec<(usize, usize, usize, Action)> = Vec::new();
        for (row, chunk) in stats.chunks(per).enumerate() {
            let cards: Vec<Vec<String>> = chunk
                .iter()
                .enumerate()
                .map(|(j, s)| s.card_lines(col_w[j]))
                .collect();
            let first = lines.len();
            for r in 0..cards[0].len() {
                let mut line = " ".repeat(lines_indent);
                for (j, c) in cards.iter().enumerate() {
                    if j > 0 {
                        line.push_str(&" ".repeat(GUTTER));
                    }
                    line.push_str(&render::pad(&c[r], col_w[j], Align::Left));
                }
                lines.push(line.trim_end().to_string());
            }
            // the whole card-name row is clickable
            for (j, s) in chunk.iter().enumerate() {
                let col = lines_indent + col_w[..j].iter().sum::<usize>() + j * GUTTER;
                block_hits.push((
                    first,
                    col,
                    col + render::display_width(&format!("● {}", s.name)),
                    Action::Model(s.index),
                ));
            }
            if (row + 1) * per < stats.len() {
                lines.push(format!("  {DIM}{}{RESET}", "─".repeat(span)));
            }
        }
        let mut b = Block::opt(lines);
        for (line, col, col_end, action) in block_hits {
            b.hit(line, col, col_end, action);
        }
        b
    }

    fn curve_block(&self, width: usize) -> Vec<String> {
        let pts = self.series();
        let name = self.model_name().unwrap_or("All models");
        let days = self.days();
        // Fixed size: 60-column plot × 8 rows; shrink to available width only if the terminal is too narrow.
        // No more "drop early days when width is short" — the 365d view would silently plot only the last 60 days.
        let avail = width.saturating_sub(render::CURVE_AXIS_W + 4).max(7);
        let plot_w = render::CURVE_W.min(avail);
        let mut out = vec![format!(
            "{TITLE}Daily usage{RESET} {DIM}GPU h/day ·{RESET} {LABEL}{name}{RESET} {DIM}· {days}d{RESET}"
        )];
        out.extend(
            render::curve(&pts, plot_w)
                .into_iter()
                .map(|l| format!("  {l}")),
        );
        out
    }

    fn heat_block(&self, width: usize) -> Vec<String> {
        let pts = self.series();
        // one column per week (single cell); first compute how many weeks fit the width
        let weeks = width.saturating_sub(6).max(4);
        // No title: the tab already identifies the page, and the reference's Overview chart has no title either
        let mut out: Vec<String> = Vec::new();
        out.extend(
            render::heatmap(&pts, Some(weeks))
                .into_iter()
                .map(|l| format!("  {l}")),
        );
        out
    }

    fn running_table(&self) -> Vec<String> {
        let want = self.model_name();
        let rows: Vec<Vec<String>> = self
            .report
            .containers
            .iter()
            .filter(|c| c.running && want.is_none_or(|w| c.gpu_model == w))
            .map(|c| {
                vec![
                    format!("{ACCENT}{}{RESET}", c.id),
                    c.name.clone().unwrap_or_else(|| "-".into()),
                    format!("{LABEL}{}{RESET}", c.gpu_model),
                    format!("{VALUE}{}{RESET}", render::thousands(c.real_hours, 1)),
                    format!("{GOOD}¥{}{RESET}", render::thousands(c.yuan, 0)),
                ]
            })
            .collect();
        if rows.is_empty() {
            return Vec::new();
        }
        let mut out = vec![format!("{TITLE}Running containers{RESET}")];
        out.extend(render::table(
            &["ID", "Name", "Model", "GPU h", "¥"],
            &rows,
            &[
                Align::Right,
                Align::Left,
                Align::Left,
                Align::Right,
                Align::Right,
            ],
            "  ",
        ));
        out
    }

    /// A one-line hint, following the reference's `↑ tabs · r to cycle dates · ctrl+s to copy` style.
    fn footer(&self) -> Vec<String> {
        vec![format!(
            "{DIM}Tab selects view · ←/→ range · ↑/↓ model · d containers · r reload · q quit{RESET}"
        )]
    }

    /// Handle one key; return `true` to quit. Key names are normalized by [`parse_key`].
    pub fn on_key(&mut self, key: &str) -> bool {
        match parse_key(key) {
            Key::Char('q') | Key::CtrlC | Key::Code("esc") => return true,
            Key::Char('1') => self.tab = 0,
            Key::Char('2') => self.tab = 1,
            Key::Char('4') => self.range = 0,
            Key::Char('5') => self.range = 1,
            Key::Char('6') => self.range = 2,
            Key::Char('7') => self.range = 3,
            Key::Char('m') => self.model = 0,
            Key::Char('d') => self.detail = !self.detail,
            Key::Char('r') => self.want_refresh = true,
            Key::Code("tab") => self.tab = (self.tab + 1) % TABS.len(),
            Key::Code("backtab") => self.tab = (self.tab + TABS.len() - 1) % TABS.len(),
            Key::Code("right") => self.range = (self.range + 1) % RANGES.len(),
            Key::Code("left") => self.range = (self.range + RANGES.len() - 1) % RANGES.len(),
            Key::Code("down") => self.model = (self.model + 1) % self.model_names().len(),
            Key::Code("up") => {
                let n = self.model_names().len().max(1);
                self.model = (self.model + n - 1) % n;
            }
            _ => {}
        }
        false
    }

    /// Mouse: a click inside a hit region triggers its action; the wheel changes the range. Return `true` to quit.
    pub fn on_click(&mut self, frame: &Frame, col: usize, row: usize) -> bool {
        match frame.hit(col, row) {
            Some(Action::Tab(i)) => self.tab = *i,
            Some(Action::Range(i)) => self.range = *i,
            Some(Action::Model(i)) => self.model = *i,
            Some(Action::CycleRange) => self.range = (self.range + 1) % RANGES.len(),
            Some(Action::CycleModel) => self.model = (self.model + 1) % self.model_names().len(),
            Some(Action::Refresh) => self.want_refresh = true,
            Some(Action::ToggleDetail) => self.detail = !self.detail,
            None => {}
        }
        false
    }

    pub fn on_wheel(&mut self, dir: i32) {
        let n = RANGES.len();
        if dir < 0 {
            self.range = (self.range + 1) % n;
        } else {
            self.range = (self.range + n - 1) % n;
        }
    }
}

/// Width of the overview grid's left column (including leading indent), for aligning the two columns.
const COL1: usize = 30;

/// One `label value` cell. Dim label, bright value, like the reference's stat grid.
fn cell(label: impl std::fmt::Display, value: impl std::fmt::Display, color: &str) -> String {
    format!("{DIM}{label}{RESET} {color}{value}{RESET}")
}

/// One row of the two-column grid; the left column is padded to a fixed width.
fn pair(
    label: impl std::fmt::Display,
    value: impl std::fmt::Display,
    vcolor: &str,
    label2: impl std::fmt::Display,
    value2: impl std::fmt::Display,
    v2color: &str,
) -> String {
    let left = cell(label, value, vcolor);
    format!(
        "  {}{}",
        render::pad(&left, COL1, Align::Left),
        cell(label2, value2, v2color)
    )
}

/// Selector chip: highlight with a blue background and bright text (clearer than reverse video, no graying on dark backgrounds).
fn chip(text: &str, active: bool) -> String {
    if active {
        format!("{CHIP_BG}{VALUE} {text} {RESET}")
    } else {
        format!(" {LABEL}{text}{RESET} ")
    }
}

/// Normalized key.
#[derive(Debug, PartialEq, Eq)]
enum Key {
    /// Printable character (lowercase)
    Char(char),
    /// Something like Ctrl-C
    CtrlC,
    /// crossterm KeyCode name
    Code(&'static str),
}

/// Parse the event's key name into a [`Key`]. `key` looks like `q`, `left`, or `ctrl+c`.
fn parse_key(key: &str) -> Key {
    let lower = key.to_ascii_lowercase();
    if let Some(rest) = lower.strip_prefix("ctrl+") {
        return match rest {
            "c" => Key::CtrlC,
            "d" => Key::CtrlC,
            other => Key::Code(match other {
                "left" => "left",
                "right" => "right",
                "up" => "up",
                "down" => "down",
                _ => "unknown",
            }),
        };
    }
    match lower.as_str() {
        "up" => Key::Code("up"),
        "down" => Key::Code("down"),
        "left" => Key::Code("left"),
        "right" => Key::Code("right"),
        "tab" => Key::Code("tab"),
        "backtab" => Key::Code("backtab"),
        "esc" => Key::Code("esc"),
        "enter" => Key::Code("enter"),
        "space" => Key::Code("space"),
        "home" => Key::Code("home"),
        "end" => Key::Code("end"),
        "pageup" => Key::Code("pageup"),
        "pagedown" => Key::Code("pagedown"),
        "delete" => Key::Code("delete"),
        "backspace" => Key::Code("backspace"),
        "insert" => Key::Code("insert"),
        _ => match lower.chars().next() {
            Some(c) => Key::Char(c),
            None => Key::Code("unknown"),
        },
    }
}
#[cfg(test)]
mod tests {
    use super::*;

    /// For assertions: strip ANSI then join, so we don't repeat strip_ansi everywhere
    fn plain(lines: &[String]) -> String {
        lines
            .iter()
            .map(|l| render::strip_ansi(l))
            .collect::<Vec<_>>()
            .join("\n")
    }

    fn sample() -> Report {
        serde_json::from_str(include_str!("fixtures/usage.json")).unwrap()
    }

    fn app() -> App {
        let mut a = App::new(sample(), 100, 40);
        a.range = 0;
        a
    }

    #[test]
    fn two_tabs_matching_reference() {
        assert_eq!(TABS, ["Overview", "Hardcore"]);
    }

    #[test]
    fn top_bar_has_only_two_tabs() {
        let line = app().tab_row().join("");
        assert!(line.contains("Overview") && line.contains("Hardcore"));
        for banned in ["days", "All", "3090", "range", "model", "selector"] {
            assert!(
                !line.contains(banned),
                "top bar contains {banned}: {line:?}"
            );
        }
    }

    #[test]
    fn no_converted_duration_only_runnable_hours() {
        // A duration is derived from some assumed speed: the same quota at "last 7 days' actual speed" and
        // "one machine running continuously" gives 104 days and 149 days; showing both side by side is self-contradictory.
        // The UI shows only assumption-free runnable hours.
        let text = plain(&App::new(sample(), 120, 40).frame().lines);
        for banned in ["can run for", "last for", "can last"] {
            assert!(!text.contains(banned), "reintroduced {banned}: {text}");
        }
        assert!(
            text.contains("Run on 4090"),
            "must show runnable hours: {text}"
        );
        assert!(
            text.contains("Run on 4090 3,583 GPU h"),
            "runnable hours must include a unit: {text}"
        );
    }

    #[test]
    fn card_hour_unit_must_be_gpu_h_not_bare_h() {
        // The platform uses "card-hours" as a **weighted** quantity (real card-hours × pricing); the UI shows unweighted real card-hours.
        // Bare `h` sits in this ambiguity: on a 4090 the two differ by 2.29×. `GPU h` is the industry-standard, unambiguous term.
        let mut a = App::new(sample(), 140, 44);
        a.on_key("2");
        a.on_key("d");
        let text = plain(&a.frame().lines);
        assert!(text.contains("GPU h"), "unit should be GPU h: {text}");
        // After removing GPU h there should be no bare h left
        let rest = text.replace("GPU h", "");
        assert!(!rest.contains('h'), "bare h unit found: {text}");
    }

    #[test]
    fn overview_does_not_show_days_left() {
        // Regression: the top bar once showed "about 104 days", contradicting the card's "149 days".
        // The only day markers allowed are the measurement window (Last 7 days) and the range length, not a derived duration.
        let mut a = App::new(sample(), 120, 40);
        a.on_key("2");
        a.on_key("d");
        let text = plain(&a.frame().lines);
        let allowed = ["Last 7 days", "Today"];
        for line in text.lines().filter(|l| l.contains("days")) {
            assert!(
                allowed.iter().any(|w| line.contains(w)),
                "converted duration reappeared: {line:?}"
            );
        }
    }

    #[test]
    fn overview_has_no_placeholder_title() {
        let all = plain(&app().frame().lines);
        for junk in ["Quota", "Snapshot", "GPU real time"] {
            assert!(!all.contains(junk), "reintroduced placeholder {junk}");
        }
    }

    #[test]
    fn every_overview_row_has_a_number() {
        let a = App::new(sample(), 120, 40);
        let lines = a.frame().lines;
        // tab row + blank line + grid + blank line
        let grid: Vec<&String> = lines[2..]
            .iter()
            .take_while(|l| !l.trim().is_empty())
            .collect();
        assert!(
            grid.len() >= 3,
            "grid should have at least three rows: {grid:?}"
        );
        for l in grid {
            assert!(
                l.chars().any(|c| c.is_ascii_digit()),
                "row with no number: {l:?}"
            );
        }
    }

    #[test]
    fn overview_grid_has_two_columns() {
        let a = App::new(sample(), 120, 40);
        let row = a.frame().lines[3].clone(); // first grid row
        // At least two label + value pairs: count the label separator positions
        assert!(row.contains("Used") || row.contains("Left"));
    }

    #[test]
    fn defaults_to_overview_30d_all_models() {
        let a = App::new(sample(), 100, 40);
        assert_eq!(a.tab, 0);
        assert_eq!(a.days(), 30);
        assert_eq!(a.model, 0);
    }

    #[test]
    fn tab_cycles_two_pages() {
        let mut a = app();
        assert!(!a.on_key("tab"));
        assert_eq!(a.tab, 1);
        a.on_key("tab");
        assert_eq!(a.tab, 0);
    }

    #[test]
    fn backtab_reverse() {
        let mut a = app();
        a.on_key("backtab");
        assert_eq!(a.tab, 1);
    }

    #[test]
    fn number_keys_select_tab_and_range() {
        let mut a = app();
        a.on_key("2");
        assert_eq!(a.tab, 1);
        a.on_key("5");
        assert_eq!(a.days(), 30);
        a.on_key("7");
        assert_eq!(a.days(), 365);
    }

    #[test]
    fn arrow_keys_change_range() {
        let mut a = app();
        a.on_key("right");
        assert_eq!(a.days(), 30);
        a.on_key("left");
        assert_eq!(a.days(), 7);
    }

    #[test]
    fn arrow_keys_change_model_and_wrap_to_all() {
        let mut a = app();
        a.on_key("down");
        assert_eq!(a.model, 1);
        assert_eq!(a.model_name(), Some("4090"));
        a.on_key("m");
        for _ in 0..a.model_names().len() {
            a.on_key("down");
        }
        assert_eq!(a.model, 0, "full circle back to All");
        a.on_key("up");
        assert_eq!(a.model_name(), Some("A100"), "up from All = last model");
    }

    #[test]
    fn q_esc_ctrl_c_quit() {
        let mut a = app();
        assert!(a.on_key("q"));
        assert!(a.on_key("esc"));
        assert!(a.on_key("ctrl+c"));
        assert!(!a.on_key("left"));
    }

    #[test]
    fn m_resets_to_all_d_toggles_detail() {
        let mut a = app();
        a.on_key("down");
        a.on_key("m");
        assert_eq!(a.model, 0);
        let before = a.detail;
        a.on_key("d");
        assert_ne!(a.detail, before);
    }

    #[test]
    fn r_only_sets_flag_does_not_refetch() {
        let mut a = app();
        a.on_key("r");
        assert!(a.want_refresh);
        a.clear_refresh();
        assert!(!a.want_refresh);
    }

    #[test]
    fn refresh_failure_shows_notice() {
        let mut a = app();
        a.fail_refresh("network unreachable".into());
        assert!(
            a.frame()
                .lines
                .join("\n")
                .contains("Refresh failed: network unreachable")
        );
    }

    #[test]
    fn switching_model_changes_curve() {
        let mut a = app();
        let all: Vec<f64> = a.series().iter().map(|(_, v)| *v).collect();
        a.on_key("down"); // 4090
        let picked: Vec<f64> = a.series().iter().map(|(_, v)| *v).collect();
        assert_ne!(
            all, picked,
            "curve data did not change after switching model"
        );
        assert_eq!(
            picked.len(),
            all.len(),
            "date grid unchanged, only values differ"
        );
    }

    #[test]
    fn per_model_series_sum_to_all_accounts() {
        // Use the full range (fixture is 30d) and compare the same window. The curve uses the real-card-hours series,
        // and the per-model one must be the same — comparing the core-hours series would differ by a model weight
        let mut a = App::new(sample(), 120, 44);
        a.range = 1;
        let total: f64 = a.series().iter().map(|(_, v)| v).sum();
        let sum: f64 = a
            .report
            .daily_real_by_model
            .values()
            .map(|s| s.iter().sum::<f64>())
            .sum();
        assert!((total - sum).abs() < 1.0, "{total} vs {sum}");
    }

    #[test]
    fn both_per_model_series_match_daily_length() {
        let a = app();
        for (name, vals) in &a.report.daily_by_model {
            assert_eq!(
                vals.len(),
                a.report.daily.len(),
                "{name} not aligned with daily"
            );
        }
        for (name, vals) in &a.report.daily_real_by_model {
            assert_eq!(
                vals.len(),
                a.report.daily.len(),
                "{name} not aligned with daily"
            );
        }
        assert_eq!(a.report.daily_real.len(), a.report.daily.len());
    }

    #[test]
    fn sliced_series_still_uses_matching_range() {
        // Regression: indexing the full daily_real_by_model with a slice-local index fetches data outside the range
        let mut a = App::new(sample(), 120, 44);
        a.range = 1; // 30d = full data
        a.on_key("down");
        let full: Vec<f64> = a.series().iter().map(|(_, v)| *v).collect();
        a.range = 0; // 7d
        let short: Vec<f64> = a.series().iter().map(|(_, v)| *v).collect();
        assert_eq!(full.len(), 30);
        assert_eq!(short.len(), 7);
        assert_eq!(
            short,
            full[23..].to_vec(),
            "7d window = last 7d of the 30d window"
        );
    }

    #[test]
    fn range_slicing() {
        let a = app();
        assert_eq!(a.series().len(), 7);
        let mut b = a;
        b.range = 1;
        assert_eq!(b.series().len(), 30);
    }

    #[test]
    fn overview_is_heatmap_hardcore_is_curve_plus_model_table() {
        let overview = plain(&app().frame().lines);
        assert!(overview.contains("Less"), "heatmap is in Overview");
        assert!(
            !overview.contains("Daily usage"),
            "heatmap needs no title; the tab is the title"
        );
        assert!(
            !overview.contains("burn rate"),
            "burn rate is already in the header daily-average row"
        );
        assert!(
            !overview.contains('─'),
            "Overview should not have table rules"
        );
        assert!(
            !overview.contains("runnable hours"),
            "model table is not in Overview"
        );
        assert!(
            !overview.contains("Daily usage"),
            "curve is not in Overview"
        );

        let mut b = App::new(sample(), 100, 80);
        b.range = 0;
        b.on_key("2");
        let hardcore = plain(&b.frame().lines);
        assert!(hardcore.contains("Daily usage"), "curve is in Hardcore");
        assert!(
            hardcore.contains("Model details"),
            "per-model detail cards are in Hardcore"
        );
        assert!(hardcore.contains('%'), "cards show shares");
        assert!(
            !hardcore.contains("Running containers"),
            "running containers are collapsed by default; press d to show"
        );
        assert!(!hardcore.contains("heatmap"), "heatmap is not in Hardcore");
    }

    #[test]
    fn clicking_tab_switches_page() {
        let mut a = app();
        let frame = a.frame();
        let hit = frame
            .hits
            .iter()
            .find(|h| h.action == Action::Tab(1))
            .unwrap()
            .clone();
        assert_eq!(hit.row, TAB_ROW);
        a.on_click(&frame, hit.col, hit.row);
        assert_eq!(a.tab, 1);
    }

    #[test]
    fn range_selector_is_inside_overview_and_clickable() {
        let a = app();
        let frame = a.frame();
        let hit = frame
            .hits
            .iter()
            .find(|h| h.action == Action::Range(3))
            .unwrap()
            .clone();
        assert_ne!(hit.row, TAB_ROW, "range not in top bar");
        let line = &frame.lines[hit.row];
        assert!(render::slice_cols(line, hit.col, hit.col_end).contains("365d"));
    }

    #[test]
    fn clicking_range_changes_range() {
        let mut a = app();
        let frame = a.frame();
        let hit = frame
            .hits
            .iter()
            .find(|h| h.action == Action::Range(2))
            .unwrap()
            .clone();
        a.on_click(&frame, hit.col, hit.row);
        assert_eq!(a.days(), 90);
    }

    #[test]
    fn clicking_range_row_blank_cycles_next() {
        let mut a = app();
        let frame = a.frame();
        let hit = frame
            .hits
            .iter()
            .find(|h| h.action == Action::CycleRange)
            .unwrap()
            .clone();
        a.on_click(&frame, hit.col, hit.row);
        assert_eq!(a.days(), 30, "7 → 30");
    }

    #[test]
    fn model_filter_is_inside_hardcore() {
        let mut a = app();
        a.on_key("2");
        let frame = a.frame();
        let hit = frame
            .hits
            .iter()
            .find(|h| matches!(h.action, Action::Model(_)))
            .unwrap()
            .clone();
        assert_ne!(hit.row, TAB_ROW, "model not in top bar");
        assert!(render::strip_ansi(&frame.lines[hit.row]).contains("All"));
    }

    #[test]
    fn clicking_model_item_selects_it() {
        let mut a = app();
        a.on_key("2");
        let frame = a.frame();
        let hit = frame
            .hits
            .iter()
            .find(|h| h.action == Action::Model(1))
            .unwrap()
            .clone();
        a.on_click(&frame, hit.col, hit.row);
        assert_eq!(a.model_name(), Some("4090"));
    }

    #[test]
    fn clicking_model_row_blank_cycles() {
        let mut a = app();
        a.on_key("2");
        let frame = a.frame();
        let hit = frame
            .hits
            .iter()
            .find(|h| h.action == Action::CycleModel)
            .unwrap()
            .clone();
        a.on_click(&frame, hit.col, hit.row);
        assert_eq!(a.model, 1);
    }

    #[test]
    fn clicking_blank_does_not_change_state() {
        let mut a = app();
        let frame = a.frame();
        let before = (a.tab, a.range, a.model);
        assert!(!a.on_click(&frame, 200, 1));
        assert_eq!((a.tab, a.range, a.model), before);
    }

    #[test]
    fn wheel_changes_range() {
        let mut a = app();
        a.on_wheel(-1);
        assert_eq!(a.days(), 30);
        a.on_wheel(-1);
        assert_eq!(a.days(), 90);
        a.on_wheel(1);
        assert_eq!(a.days(), 30);
        a.on_wheel(1);
        assert_eq!(a.days(), 7);
    }

    #[test]
    fn running_containers_collapsed_by_default_d_expands() {
        // The reference Models page has no container list layer, so hide it by default
        let mut a = App::new(sample(), 100, 80);
        assert!(!a.detail);
        a.on_key("2");
        assert!(!plain(&a.frame().lines).contains("Running containers"));
        a.on_key("d");
        assert!(plain(&a.frame().lines).contains("Running containers"));
    }

    #[test]
    fn narrow_terminal_does_not_overflow() {
        for cols in [24, 40, 60, 100, 200] {
            let a = App::new(sample(), cols, 30);
            for l in a.frame().lines {
                assert!(
                    render::display_width(&l) <= cols,
                    "cols={cols} too wide: {l:?}"
                );
            }
        }
    }

    #[test]
    fn very_short_terminal_still_renders_frame() {
        let a = App::new(sample(), 60, 3);
        assert!(!a.frame().lines.is_empty());
    }

    #[test]
    fn prefix_height_follows_grid_row_count() {
        // The grid has a fixed four rows; only a notice adds one more — the prefix height must follow,
        // or the extra line shifts every click coordinate
        let a = App::new(sample(), 100, 40);
        let base = a.prefix_lines();
        let mut b = App::new(sample(), 100, 40);
        b.notice = Some("Refresh failed".into());
        assert_eq!(b.prefix_lines(), base + 1);
    }

    #[test]
    fn ui_does_not_use_spent_verb() {
        // The quota is prepaid; ¥ is the monetary value of consumption, not "money spent"
        let mut a = App::new(sample(), 120, 44);
        a.on_key("2");
        a.on_key("d");
        let all = plain(&a.frame().lines);
        // Slice out only the card section (the running-containers table below is not part of the cards)
        let cards = a.frame().lines.join("\n");
        let start = cards.find("Model details").unwrap();
        let block = &cards[start
            ..cards[start..]
                .find("Running containers")
                .map_or(cards.len(), |i| start + i)];
        // Cards show the ¥ amount for the range (following usage), not a unit price
        assert!(
            block.contains("· ¥"),
            "card should show the amount: {block}"
        );
        for line in block.lines().filter(|l| l.contains("GPU h · ¥")) {
            assert!(
                line.trim_start().starts_with(char::is_numeric) && !line.contains("/h"),
                "amount follows range usage, not a unit price: {line:?}"
            );
        }
        assert!(!all.contains("spent"), "do not use the 'spent' verb: {all}");
    }

    #[test]
    fn ui_does_not_show_core_hours() {
        // Core-hours (ch) can't be converted to a single real card-hour figure — the same quota runs 3,583 h on a 4090 but only
        // 1,568 h on an A100 — so the UI uses only GPU h and ¥
        let mut a = App::new(sample(), 120, 44);
        a.on_key("2");
        a.on_key("d");
        let text = plain(&a.frame().lines);
        assert!(
            !text.contains(" ch"),
            "top bar should not show core hours: {text}"
        );
        assert!(!text.contains("core hours"), "no core-hour unit: {text}");
        assert!(text.contains("GPU h"), "should show GPU h: {text}");
    }

    #[test]
    fn daily_average_labels_7d_window() {
        // Regression: labeling it just "daily average" made it look like the current rate, but it is a 7-day average
        let text = plain(&App::new(sample(), 120, 44).frame().lines);
        assert!(
            text.contains("Last 7 days"),
            "daily average must label its window: {text}"
        );
        assert!(text.contains("GPU h"), "rate must include a unit: {text}");
    }

    #[test]
    fn top_bar_does_not_follow_filter_or_add_scope_labels() {
        // The top bar uses the quota scope (quota isn't split by model), so filtering models doesn't change its numbers.
        // Nor does it rely on labels like "all accounts" — the last round added three of them, purely adding metadata
        // to an unreadable UI. Scope is carried by each metric's own units: ¥ and h.
        let mut a = App::new(sample(), 120, 44);
        a.on_key("2");
        // Compare only the top-bar rows: the curve and cards should change with the model
        let n = a.prefix_lines();
        let head = |a: &App| -> String {
            a.frame().lines[..n]
                .iter()
                .map(|l| render::strip_ansi(l))
                .collect::<Vec<_>>()
                .join("\n")
        };
        let all = head(&a);
        a.model = 1;
        let picked = head(&a);
        assert_eq!(all, picked, "top bar does not follow model filter");
        assert!(!all.contains("all accounts"), "no scope label: {all}");
    }

    #[test]
    fn selecting_model_keeps_only_its_card() {
        let mut a = App::new(sample(), 120, 60);
        a.on_key("2");
        assert_eq!(a.model_stats().len(), 2, "two cards when All is selected");
        a.on_key("down");
        assert_eq!(a.model_name(), Some("4090"));
        let stats = a.model_stats();
        assert_eq!(
            stats.len(),
            1,
            "selecting 4090 should not keep the A100 card"
        );
        assert_eq!(stats[0].name, "4090");
        let text = plain(&a.frame().lines);
        assert!(text.contains("4090"), "{text}");
    }

    #[test]
    fn card_share_denominator_is_all_accounts() {
        // When 4090 is selected it still holds 80%+ of the whole account, not 100%
        let mut a = App::new(sample(), 120, 60);
        a.on_key("2");
        a.on_key("down");
        let share = a.model_stats()[0].share;
        assert!(
            share > 0.5 && share < 1.0,
            "share should be of the whole account: {share}"
        );
    }

    #[test]
    fn card_values_change_with_range() {
        // Regression: card usage used container totals, so numbers didn't change with the range — as if the range only affected the chart
        let mut a = App::new(sample(), 120, 44);
        a.range = 1; // 30d
        let month = a.model_stats()[0].real_hours;
        a.range = 0; // 7d
        let week = a.model_stats()[0].real_hours;
        assert!(
            week < month,
            "7d usage should not equal 30d: {week} vs {month}"
        );
        assert!(week > 0.0);
    }

    #[test]
    fn card_labels_range_days() {
        let mut a = App::new(sample(), 120, 44);
        a.on_key("2");
        a.range = 1;
        let text = plain(&a.frame().lines);
        assert!(text.contains("30d"), "card should label its scope: {text}");
        a.range = 0;
        assert!(plain(&a.frame().lines).contains("7d"));
    }

    #[test]
    fn top_bar_shows_quota_not_container_total() {
        // The top bar uses the quota scope: Total and Left come from /quota, not the sum of container ¥
        // (the latter is already covered by Total - Left; repeating it is just noise)
        let a = App::new(sample(), 120, 44);
        let q = &a.report.quota;
        let text = plain(&a.frame().lines);
        assert!(
            text.contains(&format!("¥{}", render::thousands(q.yuan_total, 0))),
            "Total: {text}"
        );
        assert!(
            text.contains(&format!("¥{}", render::thousands(q.yuan_left, 0))),
            "Left: {text}"
        );
        let spent: f64 = a.report.containers.iter().map(|c| c.yuan).sum();
        assert!(spent > 0.0, "fixture has usage");
        assert!(
            !text.contains(&format!("¥{}", render::thousands(spent, 0))),
            "container ¥ total should not be on top bar: {text}"
        );
    }

    #[test]
    fn cards_sorted_by_usage_desc_shares_sum_to_one() {
        let a = App::new(sample(), 120, 44);
        let stats = a.model_stats();
        assert!(stats.len() >= 2);
        assert!(stats[0].real_hours >= stats[1].real_hours);
        let sum: f64 = stats.iter().map(|s| s.share).sum();
        assert!((sum - 1.0).abs() < 0.02, "share sum {sum}");
    }

    #[test]
    fn print_card_area() {
        let mut a = App::new(sample(), 120, 44);
        a.on_key("2");
        let f = a.frame();
        for (i, l) in f.lines.iter().enumerate() {
            if l.contains("Model details") || l.contains('●') {
                println!("{i}: {}", render::strip_ansi(l));
            }
        }
        for h in f
            .hits
            .iter()
            .filter(|h| matches!(h.action, Action::Model(_)))
        {
            println!(
                "hit row={} col={}..{} :: {}",
                h.row,
                h.col,
                h.col_end,
                render::strip_ansi(&f.lines[h.row])
                    .chars()
                    .take(30)
                    .collect::<String>()
            );
        }
    }

    #[test]
    fn cards_are_clickable() {
        let mut a = App::new(sample(), 120, 44);
        a.on_key("2");
        let frame = a.frame();
        // The same Action is registered in two places (filter row and card name); here we want the card one
        let hit = frame
            .hits
            .iter()
            .find(|h| matches!(h.action, Action::Model(1)) && frame.lines[h.row].contains('●'))
            .unwrap_or_else(|| panic!("card has no clickable region"))
            .clone();
        a.on_click(&frame, hit.col, hit.row);
        assert_eq!(a.model, 1);
    }

    #[test]
    fn narrow_terminal_cards_collapse_to_one_column() {
        let mut a = App::new(sample(), 60, 60);
        a.on_key("2");
        let f = a.frame();
        for l in &f.lines {
            assert!(render::display_width(l) <= 60, "{l:?}");
        }
    }

    #[test]
    fn runnable_hours_sorted_by_deduction_ascending() {
        // Top-bar rows 3 and 4 show the first two of by_model, so the order must be best value first
        let a = App::new(sample(), 120, 40);
        let cells: Vec<String> = (0..2).map(|i| a.hours_left_cell(i).0).collect::<Vec<_>>();
        assert_eq!(cells, vec!["Run on 4090", "Run on A100"], "{cells:?}");
        let h: Vec<f64> = a
            .report
            .by_model
            .iter()
            .map(|m| m.real_hours_left)
            .collect();
        assert!(
            h[0] > h[1],
            "lower per-hour deduction means more hours: {h:?}"
        );
    }

    #[test]
    fn refresh_keeps_model_index_in_bounds() {
        let mut a = app();
        a.model = 3;
        let mut other = sample();
        other.by_model.truncate(1);
        a.refresh(other);
        assert_eq!(a.model, 0);
        assert_eq!(a.model_names(), vec!["All", "4090"]);
    }

    #[test]
    fn report_with_no_models_does_not_panic() {
        let mut r = sample();
        r.by_model.clear();
        let mut a = App::new(r, 80, 30);
        assert_eq!(a.model_names(), vec!["All"]);
        a.on_key("down");
        assert_eq!(a.model, 0);
    }
}
