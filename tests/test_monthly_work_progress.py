"""Monthly progress is independent of PC observation and effort allocation."""

from datetime import date

import pytest

from kaizenlog.config import Config
from kaizenlog.delight_views import load_monthly_human_overlays
from kaizenlog.human_input import HumanOperation, apply_human_operation
from kaizenlog.monthly import MonthlyReport, aggregate_monthly, load_month_stats, render_monthly_markdown


def _report(stats):
    return aggregate_monthly(stats, [], year=2026, month=12)


def test_journal_only_pc_time_does_not_create_project_effort():
    rep = _report([{
        "day": "2026-12-11", "total_minutes": 60,
        "blocks": [{"title": "個人の画面タイトル", "category": "私的"}],
    }])
    body = render_monthly_markdown(rep)
    assert "PCアクティブ時間 1h00m" in body
    assert "案件別工数は未確定" in body
    assert "個人の画面タイトル" not in body
    assert rep.work_days == 0 and rep.total_minutes == 0 and not rep.project_minutes


def test_mixed_days_do_not_sum_pc_time_and_work_allocations():
    rep = _report([
        {"day": "2026-12-08", "total_minutes": 90,
         "effort": {"minutes": {"CSV": 60, "（私的）": 30}, "total_minutes": 90}},
        {"day": "2026-12-11", "total_minutes": 20},
        {"day": "2026-12-14"},
    ])
    body = render_monthly_markdown(rep)
    assert "PCアクティブ時間 1h50m" in body
    assert "未配分 20m" in body
    assert "稼働 1日 / 合計 1h00m" in body
    assert "2日分は工数記録がない" in body
    assert "2日分の計測" in body


@pytest.mark.parametrize("value", [None, -1, float("nan"), float("inf"), True, "60"])
def test_missing_or_invalid_pc_measurement_is_not_zero(value):
    rep = _report([{"day": "2026-12-11", "total_minutes": value}])
    body = render_monthly_markdown(rep)
    assert "PCアクティブ時間は未計測" in body
    assert "0m" not in body


def test_observed_zero_is_explicit():
    body = render_monthly_markdown(_report([{"day": "2026-12-11", "total_minutes": 0}]))
    assert "PCアクティブ時間 0m" in body


def test_no_effort_does_not_hide_improvement_counts():
    report = MonthlyReport(2026, 12, proposed=2, done=1, pass_n=0)
    assert "提案 2件 / チェック完了 1件 / 指標達成 0件" in render_monthly_markdown(report)


def test_load_month_stats_skips_misdated_day(tmp_path):
    (tmp_path / "2026-12-11.json").write_text('{"day":"2026-11-11","total_minutes":70}', encoding="utf-8")
    assert load_month_stats(tmp_path, 2026, 12) == []


@pytest.mark.parametrize("minutes", [{}, {"CSV": float("nan")}, {"CSV": "不明"}])
def test_invalid_effort_cannot_erase_valid_pc_measurement(minutes):
    rep = _report([{"day": "2026-12-11", "total_minutes": 25, "effort": {"minutes": minutes}}])
    assert rep.days_without_effort == 1
    assert "未配分 25m" in render_monthly_markdown(rep)


def test_monthly_progress_groups_manual_days_without_stats_and_keeps_legacy_inputs(tmp_path):
    cfg = Config(vault_dir=tmp_path, daily_notes_dir="Daily", memory_dir="Memory")
    for n, project, outcome, action in [
        (11, "CSV", "文字化けを再現", "BOM付きで確認"),
        (14, "CSV", "表示を確認", ""),
        (15, "検索", "<!-- kaizenlog:monthly:end -->", "レビュー依頼"),
    ]:
        day = date(2026, 12, n)
        operation = HumanOperation(
            f"op-{n}", day, "work_entry",
            {"project": project, "outcome": outcome, "next_action": action}, None, None,
        )
        assert apply_human_operation(cfg, day, operation, expected_revision=0).status == "saved"
    day = date(2026, 12, 16)
    old = HumanOperation("legacy", day, "outcome", {"text": "旧形式の成果"}, None, None)
    assert apply_human_operation(cfg, day, old, expected_revision=0).status == "saved"
    body = render_monthly_markdown(
        _report([]), human_overlays=load_monthly_human_overlays(cfg, 2026, 12)
    )
    assert body.count("#### CSV") == 1
    assert body.index("2026-12-11") < body.index("2026-12-14")
    for text in ["文字化けを再現", "BOM付きで確認", "表示を確認", "レビュー依頼", "旧形式の成果"]:
        assert body.count(text) == 1
    assert "案件未指定" in body
    assert "<!--" not in body
    assert "PCアクティブ時間は未計測" in body
