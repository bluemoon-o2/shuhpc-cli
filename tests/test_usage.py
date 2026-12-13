"""Quota conversion and consumption analysis.

Covers per-model GPU hour conversion, quota deductions, daily estimates and JSON output.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

import pytest

from shuhpc.usage import (
    CST,
    YUAN_PER_CORE_HOUR,
    build_report,
    collect_containers,
    core_hours_per_card_hour,
    core_hours_per_real_hour,
    curve,
    daily_series,
    display_width,
    framed_progress_bar,
    heatmap,
    humanize,
    pad,
    parse_duration,
    parse_quota,
    render_text,
    yuan_per_card_hour,
    yuan_per_real_hour,
)


class FakeTemplate:
    def __init__(self, gpu_model: str, pricing: float, gpu: int = 1) -> None:
        self.gpuModel = gpu_model
        self.pricing = pricing
        self.gpu = gpu


class FakeNotebook:
    def __init__(
        self,
        id: int,
        pricing: float,
        gpu_model: str = "4090",
        card_seconds: float = 0.0,
        status: str = "Succeeded",
        start: str = "2026-10-01 00:00:00",
        end: str = "2026-10-02 00:00:00",
    ) -> None:
        self.id = id
        self.showName = f"c{id}"
        self.status = status
        self.namespace = "shu-ai"
        self.sysPodTemplates = FakeTemplate(gpu_model, pricing)
        self.expenditure = card_seconds or None
        self.expenditureFormat = None
        self.createTime = start
        self.updateTime = end
        self.lastDeductionTime = end


class TestParseDuration:
    def test_card_hours_and_minutes(self) -> None:
        assert parse_duration("122\u5361\u5c0f\u65f638\u5206") == 122 + 38 / 60

    def test_only_minutes(self) -> None:
        assert parse_duration("11\u5206") == 11 / 60

    def test_empty_values(self) -> None:
        assert parse_duration(None) == 0.0
        assert parse_duration("") == 0.0

    def test_with_decimal(self) -> None:
        assert parse_duration("1.5\u5361\u5c0f\u65f6") == 1.5

    def test_quota_format(self) -> None:
        assert parse_quota("200000\u6838\u5c0f\u65f6") == 200000

    def test_core_minutes_must_not_be_dropped(self) -> None:
        # Regression: the platform writes "59 core min"; the earlier regex only matched "59 min",
        # so those 59 minutes were silently dropped
        assert parse_quota("130812\u6838\u5c0f\u65f659\u6838\u5206") == 130812 + 59 / 60


class TestBillingFactors:
    def test_weighted_card_hours_conversion_is_constant(self) -> None:
        # The weight is already included in card-hours, so these two factors are model-independent
        assert core_hours_per_card_hour() == 80
        assert yuan_per_card_hour() == 3.84
        assert YUAN_PER_CORE_HOUR == 0.048

    def test_per_real_hour_deduction_varies_by_model(self) -> None:
        # This is where the model difference lies: 4090 = 35:1, A100 = 80, H20 = 120, 3090 = 24
        assert core_hours_per_real_hour(0.4375) == 35
        assert core_hours_per_real_hour(1.0) == 80
        assert core_hours_per_real_hour(1.5) == 120
        assert core_hours_per_real_hour(0.3) == 24

    def test_price_per_real_hour(self) -> None:
        assert yuan_per_real_hour(0.4375) == 1.68  # 4090
        assert yuan_per_real_hour(1.0) == 3.84  # A100
        assert yuan_per_real_hour(1.5) == 5.76  # H20

    def test_missing_pricing_defaults_to_a100(self) -> None:
        assert core_hours_per_real_hour(None) == 80
        assert yuan_per_real_hour(None) == 3.84


class TestWeightedCardHours:
    """Card-hours are a weighted quantity: expenditure/3600 = real hours × pricing."""

    def _one(self, pricing, card_seconds=3600):
        nb = FakeNotebook(1, pricing, card_seconds=card_seconds)
        return collect_containers([nb])[0]

    def test_4090_weighted_card_hours_must_be_divided_by_weight(self) -> None:
        c = self._one(0.4375)
        assert round(c.card_hours, 4) == 1.0  # platform basis: weighted card-hours
        assert round(c.real_hours, 3) == 2.286  # 1 / 0.4375 real hours
        assert c.core_hours == 80.0
        assert round(c.yuan, 2) == 3.84

    def test_a100_weight_is_one_so_card_hours_are_real_hours(self) -> None:
        c = self._one(1.0)
        assert c.real_hours == 1.0
        assert c.core_hours == 80.0

    def test_core_hours_equal_real_hours_times_weight_times_80(self) -> None:
        c = self._one(0.4375)
        assert abs(c.core_hours - c.real_hours * 0.4375 * 80) < 1e-9

    def test_cost_always_equals_core_hours_times_0_048(self) -> None:
        for w in (0.3, 0.4375, 1.0, 1.5):
            c = self._one(w)
            assert abs(c.yuan - c.core_hours * 0.048) < 1e-9


class TestSeries:
    def test_consumption_is_spread_over_lifetime(self) -> None:
        # 2 weighted card-hours over 2 days → 80 core-hours per day (core-hours depend only on
        # weighted card-hours, not on the model)
        nb = FakeNotebook(1, 0.4375, card_seconds=7200)
        containers = collect_containers([nb])
        series = daily_series(containers, days=4, today=datetime(2026, 10, 2, tzinfo=CST).date())
        assert [round(v, 2) for _, v in series] == [0.0, 0.0, 80.0, 80.0]

    def test_containers_outside_window_are_excluded(self) -> None:
        nb = FakeNotebook(
            1, 1.0, card_seconds=3600, start="2026-01-01 00:00:00", end="2026-01-02 00:00:00"
        )
        containers = collect_containers([nb])
        series = daily_series(containers, days=3, today=datetime(2026, 10, 2, tzinfo=CST).date())
        assert sum(v for _, v in series) == 0.0

    def test_running_containers_are_clipped_to_today(self) -> None:
        nb = FakeNotebook(
            1,
            0.4375,
            card_seconds=3600,
            status="Running",
            start="2026-10-02 00:00:00",
            end="2099-01-01 00:00:00",
        )
        containers = collect_containers([nb])
        assert containers[0].running is True
        series = daily_series(containers, days=2, today=datetime(2026, 10, 2, tzinfo=CST).date())
        assert round(series[-1][1], 2) == 80.0


class TestCurve:
    def _series(self, values):
        start = datetime(2026, 10, 1, tzinfo=CST).date()
        return [(start + timedelta(days=i), v) for i, v in enumerate(values)]

    def test_height_includes_border_and_x_axis(self) -> None:
        rows = curve(self._series([1, 2, 3, 4, 5]))
        # top line 1 + chart height rows (the last row is the 0 baseline) + x axis + today marker
        assert len(rows) == 1 + 8 + 2

    def test_has_top_line_and_peak_touches_the_top(self) -> None:
        rows = curve(self._series([0, 0, 100, 0, 0]), height=5)
        assert set(rows[0].replace("┼", "").strip()) == {"─"}  # the top line closes the chart
        assert rows[0].split("┼")[0].strip() == ""  # no ticks on the top line
        # the peak day fills the top row of ticks
        assert rows[1].split("┼")[0].strip() == "100"
        assert rows[1].split("┼")[1][2] in "│─╭╮"

    def test_baseline_is_at_bottom(self) -> None:
        rows = curve(self._series([1, 2, 3]), height=5)
        assert rows[-3].strip().startswith("0")
        assert "─" in rows[-3]

    def test_y_axis_ticks_decrease(self) -> None:
        rows = curve(self._series([0, 100, 50, 200]), height=4)
        ticks = [r.split("┼")[0].strip() for r in rows[1:5]]
        assert ticks[0] == "200"
        assert ticks[-1] == "0"

    def test_horizontal_plateaus_are_connected_by_lines(self) -> None:
        rows = curve(self._series([10, 50, 50, 50, 10]), height=4)
        assert any("─" in r for r in rows[:4])

    def test_x_axis_has_dates_and_is_not_truncated(self) -> None:
        rows = curve(self._series(list(range(30))), height=5)
        labels = rows[-2].split()
        assert labels
        for label in labels:
            assert len(label) == 5 and label[2] == "-"  # MM-DD is complete

    def test_last_row_marks_today(self) -> None:
        assert "Today 50" in curve(self._series([1, 2, 50]), height=5)[-1]

    def test_all_zeros_do_not_crash(self) -> None:
        assert len(curve(self._series([0, 0, 0]), height=5)) == 1 + 5 + 2

    def test_single_point_does_not_crash(self) -> None:
        assert len(curve(self._series([5]), height=5)) == 1 + 5 + 2


class TestHeatmap:
    def _series(self, n, start=(2026, 10, 1), value=1.0):
        begin = datetime(*start, tzinfo=CST).date()
        return [(begin + timedelta(days=i), value) for i in range(n)]

    def test_nine_rows_include_header_and_legend(self) -> None:
        assert len(heatmap(self._series(20))) == 9

    def test_column_count_equals_week_count(self) -> None:
        cells = heatmap(self._series(20))[1].split(" ", 1)[1]
        # 2026-10-01 is a Thursday; padding back to Monday and forward to Sunday = 4 full weeks
        assert len(cells) == 4

    def test_left_labels_are_english_weekdays(self) -> None:
        rows = heatmap(self._series(20))
        assert rows[1].startswith("Mon")
        assert rows[3].startswith("Wed")
        assert rows[5].startswith("Fri")

    def test_legend(self) -> None:
        legend = heatmap(self._series(20))[-1]
        assert "Less" in legend and "More" in legend
        assert "░" in legend and "█" in legend

    def test_month_abbreviations_appear_at_top_across_months(self) -> None:
        header = heatmap(self._series(70, start=(2026, 7, 1)))[0]
        assert "Jul" in header and "Aug" in header

    def test_narrow_window_only_labels_months_that_fit(self) -> None:
        # 8/24–10/4 spans 6 columns: the column with Sep 1 fits a 3-letter label, but Oct 1 is
        # too far right, so it is dropped
        assert heatmap(self._series(42, start=(2026, 8, 24)))[0].strip() == "Sep"

    def test_adjacent_month_labels_are_at_least_three_columns_apart(self) -> None:
        header = heatmap(self._series(70, start=(2026, 7, 1)))[0].strip()
        # no run-on labels like "JulAug"; months are marked on the column containing the 1st
        assert "JulAug" not in header
        assert header.startswith("Jul")
        assert "Aug" in header

    def test_zero_consumption_uses_empty_dot(self) -> None:
        assert "·" in heatmap(self._series(7, value=0.0))[1]

    def test_empty_input(self) -> None:
        assert heatmap([]) == []
        assert curve([]) == []


class TestHumanize:
    def test_thousands_separator(self) -> None:
        assert humanize(1531) == "1,531"
        assert humanize(999) == "999"

    def test_abbreviation_above_ten_thousand(self) -> None:
        assert humanize(15312) == "15.3k"


def test_display_width_counts_cjk_as_two_columns():
    assert display_width("\u5468\u4e00") == 4
    assert display_width("Mon") == 3
    assert display_width("") == 0


def test_pad_pads_by_display_width():
    assert display_width(pad("\u5468\u4e00", 10)) == 10
    assert display_width(pad("Mon", 4)) == 4
    assert (
        pad("\u5f88\u957f\u5f88\u957f\u5f88\u957f", 4) == "\u5f88\u957f\u5f88\u957f\u5f88\u957f"
    )  # no truncation when the width is exceeded


class TestReport:
    def _notebooks(self):
        return [
            # 1 weighted card-hour each → 80 core-hours each (the 4090 one is really 2.29 hours)
            FakeNotebook(1, 0.4375, card_seconds=3600),
            FakeNotebook(2, 1.0, "A100", card_seconds=3600),
        ]

    def _quota(self):
        return {
            "timeQuotaFormat": "1000\u6838\u5c0f\u65f6",
            "usedTimeFormat": "115\u6838\u5c0f\u65f6",
            "unUsedTimeFormat": "885\u6838\u5c0f\u65f6",
        }

    def _templates(self):
        return [FakeTemplate("4090", 0.4375), FakeTemplate("A100", 1.0)]

    def test_real_hours_available_differ_by_model(self) -> None:
        report = build_report(
            quota=self._quota(),
            notebooks=self._notebooks(),
            templates=self._templates(),
            days=7,
        )
        by_model = {m["gpu_model"]: m for m in report.models}
        # 4090 only deducts 35 per real hour, so the same quota runs 80/35 times as many hours
        assert by_model["4090"]["core_hours_per_real_hour"] == 35.0
        assert by_model["4090"]["real_hours_left"] == round(885 / 35, 1)
        assert by_model["A100"]["real_hours_left"] == round(885 / 80, 1)
        assert by_model["4090"]["real_hours_left"] > by_model["A100"]["real_hours_left"] * 2

    def test_quota_value_in_yuan_is_model_independent(self) -> None:
        report = build_report(
            quota=self._quota(),
            notebooks=self._notebooks(),
            templates=self._templates(),
            days=7,
        )
        data = report.to_dict()
        # ¥ = core-hours × 0.048, so the total/remaining ¥ does not depend on the card used
        assert data["quota"]["yuan_left"] == round(885 * 0.048)
        assert data["quota"]["yuan_total"] == round(1000 * 0.048)

    def test_models_sorted_by_deduction_rate(self) -> None:
        # The conversion table is sorted by "core-hours deducted per real hour" in ascending
        # order: cheaper cards come first and can run more hours
        report = build_report(
            quota=self._quota(),
            notebooks=self._notebooks(),
            templates=self._templates(),
            days=7,
        )
        rates = [m["core_hours_per_real_hour"] for m in report.models]
        assert rates == sorted(rates)

    def test_quota_comes_only_from_the_api(self) -> None:
        # All quota numbers come from /quota; the container list is not involved
        report = build_report(
            quota=self._quota(),
            notebooks=self._notebooks(),
            templates=self._templates(),
            days=7,
        )
        assert report.remaining_core_hours == 885
        assert report.hours_left == 885 / 80

    def test_json_distinguishes_weighted_card_hours_from_real_hours(self) -> None:
        report = build_report(
            quota=self._quota(),
            notebooks=self._notebooks(),
            templates=self._templates(),
            days=7,
        )
        by_id = {c["id"]: c for c in report.to_dict()["containers"]}
        assert by_id[1]["weighted_card_hours"] == 1.0  # 4090
        assert by_id[1]["real_hours"] == 2.29  # real GPU hours
        assert by_id[1]["core_hours_per_real_hour"] == 35.0

    def test_json_includes_daily_series_and_snapshot(self) -> None:
        report = build_report(
            quota=self._quota(),
            notebooks=self._notebooks(),
            templates=self._templates(),
            days=7,
        )
        data = report.to_dict()
        assert len(data["daily"]) == 7
        assert data["quota"]["core_hours_per_weighted_card_hour"] == 80
        assert data["snapshot_at"]
        assert data["model"] is None

    def test_no_consumption_does_not_crash(self) -> None:
        report = build_report(
            quota=self._quota(),
            notebooks=[],
            templates=self._templates(),
            days=7,
        )
        assert report.runway_days is None

    def test_model_filter_only_affects_daily_series(self) -> None:
        report = build_report(
            quota=self._quota(),
            notebooks=self._notebooks(),
            templates=self._templates(),
            days=7,
            now=datetime(2026, 10, 2, tzinfo=CST),  # fixture container dates are fixed at 2026-10
            model="A100",
        )
        assert report.model == "A100"
        # the quota is unchanged
        assert report.remaining_core_hours == 885
        # only the A100 container remains (1 weighted card-hour → 80 core-hours over 2 days)
        assert round(sum(v for _, v in report.series), 2) == 80
        assert max(v for _, v in report.series) > 0


class TestBillingIdentity:
    """Billing identity: Σ weighted card-hours × 80 = core-hours already used on the platform.

    This is the easiest place in the project to get wrong (counting the weight twice, or treating
    card-hours as real hours), so it is kept as a test rather than a reconciliation table in the
    output — users don't need to see the reconciliation, but the identity must hold.
    """

    def test_weighted_card_hours_times_80_equals_used_core_hours(self) -> None:
        notebooks = [
            FakeNotebook(1, 0.4375, card_seconds=3600 * 100),  # 4090
            FakeNotebook(2, 1.0, "A100", card_seconds=3600 * 50),
            FakeNotebook(3, 1.5, "H20", card_seconds=3600 * 20),
        ]
        containers = collect_containers(notebooks)
        core = sum(c.core_hours for c in containers)
        assert core == (100 + 50 + 20) * 80

    def test_real_hours_are_weighted_card_hours_divided_by_weight(self) -> None:
        c = collect_containers([FakeNotebook(1, 1.5, "H20", card_seconds=3600 * 60)])[0]
        assert c.card_hours == 60
        assert c.real_hours == 40


def _quota() -> dict[str, str]:
    return {
        "timeQuotaFormat": "200000\u6838\u5c0f\u65f6",
        "usedTimeFormat": "70000\u6838\u5c0f\u65f6",
        "unUsedTimeFormat": "130000\u6838\u5c0f\u65f6",
    }


def _notebooks() -> list[FakeNotebook]:
    return [
        FakeNotebook(
            1,
            0.4375,
            "4090",
            card_seconds=400 * 3600,
            status="Running",
            start="2026-09-20 00:00:00",
            end="2026-10-03 00:00:00",
        )
    ]


def _template(gpu_model: str, pricing: float = 0.4375) -> FakeTemplate:
    return FakeTemplate(gpu_model, pricing)


def _report():
    return build_report(_quota(), _notebooks(), [_template("4090"), _template("H100", 2.0)])


class TestUnits:
    """The UI shows only 'real card-hours' and ¥."""

    def test_static_output_does_not_show_ch(self) -> None:
        text = render_text(_report())
        assert "core-hours" not in text
        assert "real hours" not in text
        assert " ch" not in text, f"core-hours should not appear in the UI: {text}"

    def test_card_hour_unit_must_be_gpu_h(self) -> None:
        # The platform uses "card-hours" as a **weighted** quantity (real hours × pricing), while
        # the UI gives unweighted real card-hours. A bare `h` is ambiguous here: on a 4090 the two
        # differ by 2.29x. `GPU h` is the standard term and unambiguous.
        text = render_text(_report())
        assert "GPU h" in text, f"the unit should be GPU h: {text}"
        rest = text.replace("GPU h", "")
        assert not re.search(r"\d[\d,.]*\s*h\b", rest), f"bare h found: {text}"

    def test_consumption_rate_table_uses_real_card_hours(self) -> None:
        text = render_text(_report())
        assert "weighted card-hours" not in text, (
            "weighted card-hours are an intermediate quantity and stay off the UI"
        )
        assert "GPU h/day" in text

    def test_quota_row_shows_only_percentage_and_yuan(self) -> None:
        # Core-hours cannot be converted into a single real card-hour (the same quota runs twice
        # as many hours on a 4090 as on an A100), so the quota row only shows a percentage and ¥
        text = render_text(_report())
        head = text.split("\n")[0]
        assert "¥" in head and "%" in head
        assert "ch" not in head

    def test_json_still_keeps_core_hours_and_weighted_card_hours(self) -> None:
        # Machine-readable field names must not change just because the UI changed units
        payload = _report().to_dict()
        assert payload["quota"]["core_hours_per_weighted_card_hour"] == 80.0
        assert "weighted_card_hours" in payload["containers"][0]
        assert "used_core_hours" in payload["quota"]


class TestRealHours:
    """Real card-hour series: the UI basis, converted with each container's own weight."""

    def test_real_series_and_core_hours_series_align_elementwise(self) -> None:
        d = _report().to_dict()
        assert len(d["daily_real"]) == len(d["daily"])
        assert [p["date"] for p in d["daily_real"]] == [p["date"] for p in d["daily"]]

    def test_real_card_hours_equal_core_hours_divided_by_weight(self) -> None:
        # With a single model this is deterministic: 4090 deducts 35 core-hours per real hour
        d = _report().to_dict()
        for core, real in zip(d["daily"], d["daily_real"], strict=True):
            assert abs(real["real_hours"] - core["core_hours"] / 35.0) < 0.01

    def test_daily_average_real_card_hours_equal_last_7_day_average(self) -> None:
        rep = _report()
        assert abs(rep.burn_rate_real - sum(v for _, v in rep.real_series[-7:]) / 7) < 1e-6

    def test_yuan_per_day_converted_from_core_hours_not_real_card_hours(self) -> None:
        # ¥0.048 is the price per **core-hour**; multiplying real card-hours by a constant would
        # be wrong for some models
        rep = _report()
        assert abs(rep.burn_rate * 0.048 - rep.burn_rate_real * 0.048 * 35.0) < 1e-9

    def test_metric_accepts_only_core_and_real(self) -> None:
        with pytest.raises(ValueError, match="metric"):
            daily_series([], days=3, metric="yuan")


class TestStaticHeader:
    """The header of the static output: every line must carry data, no placeholder headings."""

    def test_no_placeholder_headings(self) -> None:
        text = render_text(_report())
        for junk in ("machine-hour quota", "snapshot"):
            assert junk not in text, f"placeholder word {junk} came back"

    def test_first_two_lines_carry_key_numbers(self) -> None:
        lines = render_text(_report()).split("\n")
        assert "%" in lines[0] and "¥" in lines[0], (
            "the first line should contain a percentage and an amount"
        )
        assert "Last 7 days" in lines[1], (
            "the second line should contain a rate and a measurement window"
        )

    def test_daily_average_states_7_day_window(self) -> None:
        # Regression: writing just "daily average" would be read as the average over the whole
        # interval, while it is actually the last 7 days
        assert "Last 7 days" in render_text(_report())

    def test_no_converted_duration(self) -> None:
        # A duration is computed under a speed assumption: the same quota yields two
        # contradictory values under "actual speed over the last 7 days" and "run continuously
        # on a dedicated machine". The UI only gives assumption-free runable hours.
        text = render_text(_report())
        assert "can still use" not in text and "can still run" not in text, f"{text}"
        assert "Runable GPU h" in text
        # The "Days" column was removed: it implied the unstated assumption of running one
        # machine continuously
        assert "Days" not in text, f"{text}"


class TestModelFilter:
    """Only models that were actually used appear in the table/filter row."""

    def test_unused_models_are_not_shown(self) -> None:
        rep = _report()
        assert [m["gpu_model"] for m in rep.models] == ["4090"], (
            "H100 was never used and should not appear"
        )

    def test_zero_usage_container_models_do_not_count_as_used(self) -> None:
        nb = _notebooks()[0]
        nb.expenditure = 0
        nb.expenditureFormat = None
        rep = build_report(_quota(), [nb], [_template("4090"), _template("A100", 1.0)])
        assert "4090" not in [m["gpu_model"] for m in rep.models]

    def test_static_output_also_excludes_unused_models(self) -> None:
        text = render_text(_report())
        assert "H100" not in text


class TestDailyByModel:
    """Per-model daily series: switching models must actually change the curve."""

    def test_one_series_per_model_with_same_length_as_daily(self) -> None:
        d = _report().to_dict()
        assert set(d["daily_by_model"]) == {"4090"}
        assert len(d["daily_by_model"]["4090"]) == len(d["daily"])

    def test_sum_of_per_model_series_equals_account_total(self) -> None:
        nb2 = FakeNotebook(
            2,
            1.0,
            "A100",
            card_seconds=40 * 3600,
            status="Running",
            start="2026-09-25 00:00:00",
            end="2026-10-03 00:00:00",
        )
        d = build_report(
            _quota(), _notebooks() + [nb2], [_template("4090"), _template("A100", 1.0)]
        ).to_dict()
        total = sum(p["core_hours"] for p in d["daily"])
        per = sum(sum(v) for v in d["daily_by_model"].values())
        assert abs(total - per) < 1.0, (total, per)

    def test_switching_models_returns_different_values(self) -> None:
        nb2 = FakeNotebook(
            2,
            1.0,
            "A100",
            card_seconds=40 * 3600,
            status="Running",
            start="2026-09-25 00:00:00",
            end="2026-10-03 00:00:00",
        )
        d = build_report(
            _quota(), _notebooks() + [nb2], [_template("4090"), _template("A100", 1.0)]
        ).to_dict()
        assert d["daily_by_model"]["4090"] != d["daily_by_model"]["A100"]
        assert any(v > 0 for v in d["daily_by_model"]["A100"])


class TestProgressBar:
    """Progress bars need a full frame; otherwise they don't read as progress bars."""

    def test_has_square_brackets(self) -> None:
        bar = framed_progress_bar(0.5, 10)
        assert bar.startswith("[") and bar.endswith("]")

    def test_frame_width_is_fixed(self) -> None:
        for ratio in (0.0, 0.34, 0.5, 1.0):
            assert display_width(framed_progress_bar(ratio, 12)) == 14

    def test_static_output_uses_framed_bars(self) -> None:
        assert "[" in render_text(_report()).split("\n")[0]
