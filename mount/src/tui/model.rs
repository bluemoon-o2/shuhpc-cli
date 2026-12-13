//! Data model for `shuhpc usage --json`.
//!
//! The Rust side does not depend on Python internals; it only recognizes this JSON (`usage.py::UsageReport.to_dict`),
//! so the only contract between the two sides is the field names in this file.

use std::collections::BTreeMap;

use serde::Deserialize;

/// The whole report. `daily` always covers the longest range (365 days); range switching slices in the front end without refetching.
#[derive(Debug, Clone, Deserialize)]
pub struct Report {
    pub snapshot_at: String,
    pub model: Option<String>,
    pub quota: Quota,
    /// Real card-hours/day, averaged over the last 7 days. This is what the UI's "daily average" uses.
    pub burn_rate_real_hours_per_day: f64,
    /// Core-hours/day, averaged over the last 7 days. Used only to convert to ¥/day (¥0.048 is the price per **core-hour**;
    /// multiplying real card-hours by a constant would be wrong per model), not displayed directly.
    #[serde(default)]
    pub burn_rate_core_hours_per_day: f64,
    pub runway_days: Option<f64>,
    /// Date grid + core-hours. The UI uses it only for dates and the slice start.
    pub daily: Vec<DayPoint>,
    /// Real card-hours/day, aligned positionally with the same date grid as `daily`. Curves/heatmaps use this.
    #[serde(default)]
    pub daily_real: Vec<DayPoint>,
    /// Model → daily usage (core-hours), aligned positionally with `daily`.
    /// Switching models must actually change the curve; a single whole-account curve means "title changed, chart didn't".
    #[serde(default)]
    pub daily_by_model: BTreeMap<String, Vec<f64>>,
    /// Same as above, in real card-hours.
    #[serde(default)]
    pub daily_real_by_model: BTreeMap<String, Vec<f64>>,
    pub by_model: Vec<ModelUsage>,
    pub containers: Vec<ContainerUsage>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct Quota {
    pub total_core_hours: f64,
    pub used_core_hours: f64,
    pub remaining_core_hours: f64,
    /// Python gives null when the total is 0
    pub used_percent: Option<f64>,
    /// Total quota converted to ¥ (¥0.048/core-hour, model-independent)
    #[serde(default)]
    pub yuan_total: f64,
    pub yuan_left: f64,
    pub yuan_per_core_hour: f64,
    pub core_hours_per_weighted_card_hour: f64,
}

#[derive(Debug, Clone, Deserialize)]
pub struct DayPoint {
    pub date: String,
    /// Daily usage value. Core-hours in `daily`, real card-hours in `daily_real` —
    /// the two series have different units but the same date grid, so they share a type, distinguished by key alias.
    #[serde(alias = "core_hours", alias = "real_hours")]
    pub hours: f64,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ModelUsage {
    pub gpu_model: String,
    pub core_hours_per_real_hour: f64,
    pub yuan_per_real_hour: f64,
    pub real_hours_left: f64,
    pub days_left: f64,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ContainerUsage {
    pub id: i64,
    pub name: Option<String>,
    pub gpu_model: String,
    pub core_hours: f64,
    pub weighted_card_hours: f64,
    pub real_hours: f64,
    pub yuan: f64,
    pub running: bool,
}

impl Report {
    /// Get the daily series for the last `days` days. Range switching in the front end doesn't refetch; all 365 days come at once.
    pub fn slice(&self, days: usize) -> &[DayPoint] {
        let (start, _) = self.slice_at(days);
        &self.daily[start..]
    }

    /// Slice start. `daily_by_model` is aligned with `daily` at equal length; use this to convert indices for per-model lookups —
    /// indexing the full array with a slice-local index fetches data outside the range (the curve has values, but wrong ones).
    pub fn slice_at(&self, days: usize) -> (usize, &[DayPoint]) {
        let n = self.daily.len();
        let start = if days >= n || days == 0 { 0 } else { n - days };
        (start, &self.daily[start..])
    }

    /// Real card-hours series for the last `days` days (used by curves/heatmaps).
    ///
    /// Shares the same start index as [`Report::slice_at`] — `daily_real` and `daily`
    /// use the same date grid, so indices must match.
    pub fn slice_real(&self, days: usize) -> &[DayPoint] {
        let (start, _) = self.slice_at(days);
        // Old JSON has no daily_real; fall back to the core-hours series: better a mislabeled unit than an empty chart
        let src = if self.daily_real.is_empty() {
            &self.daily
        } else {
            &self.daily_real
        };
        &src[start.min(src.len())..]
    }

    /// Model names with usage history (descending by remaining runnable hours: best value → most expensive).
    ///
    /// A model listed in the platform template but with no usage history carries no information from the quota perspective,
    /// so leave it out of the selector rather than showing a bunch of zero-hour cards.
    pub fn models(&self) -> Vec<&str> {
        self.by_model.iter().map(|m| m.gpu_model.as_str()).collect()
    }
}

/// The only place in the report needing date arithmetic (heatmap week columns and weekday rows); no chrono dependency.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub struct Day {
    pub y: i32,
    /// 1-12
    pub m: u32,
    /// 1-31
    pub d: u32,
}

const MONTH_ABBR: [&str; 12] = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
];

impl Day {
    pub fn parse(s: &str) -> Option<Day> {
        let mut it = s.split('-');
        let y: i32 = it.next()?.parse().ok()?;
        let m: u32 = it.next()?.parse().ok()?;
        let d: u32 = it.next()?.parse().ok()?;
        if !(1..=12).contains(&m) || !(1..=31).contains(&d) || it.next().is_some() {
            return None;
        }
        Some(Day { y, m, d })
    }

    /// Days since 1970-01-01 (Howard Hinnant's days_from_civil).
    pub fn epoch_days(self) -> i64 {
        let y = if self.m <= 2 { self.y - 1 } else { self.y } as i64;
        let era = if y >= 0 { y } else { y - 399 } / 400;
        let yoe = y - era * 400;
        let m = self.m as i64;
        let d = self.d as i64;
        let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + d - 1;
        let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
        era * 146_097 + doe - 719_468
    }

    pub fn from_epoch_days(z: i64) -> Day {
        let z = z + 719_468;
        let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
        let doe = z - era * 146_097;
        let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
        let y = yoe + era * 400;
        let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
        let mp = (5 * doy + 2) / 153;
        let d = doy - (153 * mp + 2) / 5 + 1;
        let m = if mp < 10 { mp + 3 } else { mp - 9 };
        Day {
            y: (if m <= 2 { y + 1 } else { y }) as i32,
            m: m as u32,
            d: d as u32,
        }
    }

    pub fn add_days(self, n: i64) -> Day {
        Day::from_epoch_days(self.epoch_days() + n)
    }

    /// 0 = Monday … 6 = Sunday (the heatmap renders by week columns, with Monday as each column's first row)
    pub fn weekday(self) -> usize {
        // epoch day 0 is Thursday (index 3 when Monday is 0)
        (self.epoch_days().rem_euclid(7) as usize + 3) % 7
    }

    pub fn month_abbr(self) -> &'static str {
        MONTH_ABBR[(self.m as usize).clamp(1, 12) - 1]
    }

    pub fn iso(self) -> String {
        format!("{:04}-{:02}-{:02}", self.y, self.m, self.d)
    }

    /// Short date for axis labels: `09-28`
    pub fn short(self) -> String {
        format!("{:02}-{:02}", self.m, self.d)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_date() {
        assert_eq!(
            Day::parse("2026-10-04"),
            Some(Day {
                y: 2026,
                m: 10,
                d: 4
            })
        );
        assert_eq!(Day::parse("2026-13-04"), None);
        assert_eq!(Day::parse("2026-10"), None);
        assert_eq!(Day::parse(""), None);
    }

    #[test]
    fn epoch_round_trip() {
        for iso in ["1970-01-01", "2026-10-04", "2024-02-29", "1999-12-31"] {
            let d = Day::parse(iso).unwrap();
            assert_eq!(
                Day::from_epoch_days(d.epoch_days()),
                d,
                "{iso} round-trip failed"
            );
        }
    }

    #[test]
    fn weekdays_match_1970_new_year_is_thursday() {
        // epoch day 0 = 1970-01-01 = Thursday = index 3
        assert_eq!(Day::parse("1970-01-01").unwrap().weekday(), 3);
        assert_eq!(Day::parse("2026-10-04").unwrap().weekday(), 6); // Sunday
        assert_eq!(Day::parse("2026-10-05").unwrap().weekday(), 0); // Monday
    }

    #[test]
    fn add_days_crosses_months_and_years() {
        let d = Day::parse("2026-10-04").unwrap();
        assert_eq!(d.add_days(1), Day::parse("2026-10-05").unwrap());
        assert_eq!(d.add_days(27), Day::parse("2026-10-31").unwrap());
        assert_eq!(d.add_days(28), Day::parse("2026-11-01").unwrap());
        assert_eq!(
            Day::parse("2026-12-31").unwrap().add_days(1),
            Day::parse("2027-01-01").unwrap()
        );
        assert_eq!(d.add_days(-4), Day::parse("2026-09-30").unwrap());
    }

    #[test]
    fn month_abbreviations() {
        assert_eq!(Day::parse("2026-09-28").unwrap().month_abbr(), "Sep");
        assert_eq!(Day::parse("2026-10-04").unwrap().month_abbr(), "Oct");
    }

    const SAMPLE: &str = r#"{
      "snapshot_at": "2026-10-04T18:34:44+08:00",
      "model": null,
      "quota": {"total_core_hours": 200000.0, "used_core_hours": 69344.5,
                "remaining_core_hours": 130655.5, "used_percent": 34.7,
                "yuan_left": 6271.0, "yuan_per_core_hour": 0.048,
                "core_hours_per_weighted_card_hour": 80.0},
      "burn_rate_real_hours_per_day": 41.72,
      "burn_rate_core_hours_per_day": 1460.33,
      "runway_days": 89.5,
      "daily": [{"date": "2026-09-28", "core_hours": 1412.56},
                {"date": "2026-09-29", "core_hours": 1415.45}],
      "daily_real": [{"date": "2026-09-28", "core_hours": 40.36},
                     {"date": "2026-09-29", "core_hours": 40.44}],
      "by_model": [{"gpu_model": "4090", "pricing": 0.4375,
                    "core_hours_per_real_hour": 35.0, "yuan_per_real_hour": 1.68,
                    "real_hours_left": 3733.0, "days_left": 155.5}],
      "containers": [{"id": 42502, "name": "22", "gpu_model": "4090", "pricing": 0.4375,
                      "weighted_card_hours": 123.6, "real_hours": 282.51,
                      "core_hours": 9887.9, "core_hours_per_real_hour": 35.0,
                      "yuan": 474.62, "running": true,
                      "start": "2026-09-22T16:11:01+08:00", "end": null}],
      "note": "card-hours are a weighted quantity"
    }"#;

    #[test]
    fn parse_real_json() {
        let r: Report = serde_json::from_str(SAMPLE).unwrap();
        assert_eq!(r.quota.used_percent, Some(34.7));
        assert_eq!(r.daily.len(), 2);
        assert_eq!(r.models(), vec!["4090"]);
        assert!(r.containers[0].running);
    }

    #[test]
    fn real_and_core_hours_series_have_equal_length() {
        let r: Report = serde_json::from_str(SAMPLE).unwrap();
        assert_eq!(r.daily_real.len(), r.daily.len());
        assert_eq!(r.daily_real[0].date, r.daily[0].date);
    }

    #[test]
    fn range_slicing_uses_same_start_for_both_series() {
        let r: Report = serde_json::from_str(SAMPLE).unwrap();
        // Regression: computing the start separately for each series yields cells with different dates
        assert_eq!(r.slice_real(1).len(), 1);
        assert_eq!(r.slice_real(1)[0].date, "2026-09-29");
    }

    #[test]
    fn missing_real_hours_falls_back_to_core_hours() {
        // Old JSON has no daily_real — better a mislabeled unit than an empty chart
        let s = SAMPLE.replace(
            r#""daily_real": [{"date": "2026-09-28", "core_hours": 40.36},
                     {"date": "2026-09-29", "core_hours": 40.44}],"#,
            "",
        );
        let r: Report = serde_json::from_str(&s).unwrap();
        assert!(r.daily_real.is_empty());
        assert_eq!(r.slice_real(7).len(), 2);
    }

    #[test]
    fn zero_total_gives_null_percentage() {
        let s = SAMPLE.replace("\"used_percent\": 34.7", "\"used_percent\": null");
        let r: Report = serde_json::from_str(&s).unwrap();
        assert_eq!(r.quota.used_percent, None);
    }

    #[test]
    fn range_slicing_takes_the_tail() {
        let r: Report = serde_json::from_str(SAMPLE).unwrap();
        assert_eq!(r.slice(1).len(), 1);
        assert_eq!(
            r.slice(7).len(),
            2,
            "shorter than range means return everything"
        );
        assert_eq!(r.slice(1)[0].date, "2026-09-29");
    }
}
