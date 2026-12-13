"""Daily reports and handoffs reuse confirmed work, including on unmeasured days."""

from datetime import date, timezone
from pathlib import Path

from kaizenlog.human_input import HumanDay, HumanOperation, HumanOperationRecord
from kaizenlog.nippou import generate_nippou_deterministic
from kaizenlog.resume import build_resume_section

DAY = date(2026, 12, 11)


def _entry(project, outcome, action):
    return "work_entry", {"project": project, "outcome": outcome, "next_action": action}


def _human(*operations):
    history = tuple(
        HumanOperationRecord(
            HumanOperation(f"op-{index}", DAY, kind, payload, None, None),
            "2026-12-11T08:00:00.000000Z",
            True,
        )
        for index, (kind, payload) in enumerate(operations)
    )
    return HumanDay(DAY, Path("example.json"), "loaded", len(history), history, "pending", None, None, None)


def test_report_uses_confirmed_work_in_its_primary_sections_once():
    human = _human(
        _entry("CSV出力", "文字化けを再現", "Excelで開く"),
        _entry("検索", "索引を確認", "性能を測る"),
    )
    report = generate_nippou_deterministic(
        {"total_minutes": 60}, timezone.utc, "- [ ] 以前の案",
        open_kzn_actions=[("KZN-20261211-001", "別の候補")], human_day=human,
    )
    outcomes, plans = report.split("【成果・進捗】")[1].split("【明日の予定】")
    for project, outcome, action in (("CSV出力", "文字化けを再現", "Excelで開く"), ("検索", "索引を確認", "性能を測る")):
        assert any(project in line and outcome in line for line in outcomes.splitlines())
        assert any(project in line and action in line for line in plans.splitlines())
        assert report.count(outcome) == report.count(action) == 1
    assert outcomes.index("文字化けを再現") < outcomes.index("合計 1時間0分")
    assert all(text not in plans for text in ("引き続き上記対応", "以前の案", "別の候補"))


def test_legacy_human_input_precedes_automatic_clues_and_preserves_source():
    human = _human(
        ("outcome", {"text": "CSVの不具合を再現"}),
        ("next_action", {"text": "文字コードを検証", "source": "kzn", "source_id": "KZN-20261211-001"}),
    )
    stats = {"blocks": [{"app": "Code.exe", "end": "2026-12-11T17:00:00+09:00", "minutes": 10}]}
    report = generate_nippou_deterministic(stats, timezone.utc, human_day=human)
    handoff = build_resume_section(stats, human_day=human)
    assert "CSVの不具合を再現" in report.split("【成果・進捗】")[1].split("【明日の予定】")[0]
    assert "文字コードを検証" in report.split("【明日の予定】")[1]
    assert "本人入力" in report and "KZN-20261211-001" in report
    assert "CSVの不具合を再現" in handoff
    assert handoff.index("文字コードを検証") < handoff.index("Code.exe")
    assert "最終作業ブロックから状態を復元" not in handoff


def test_manual_only_no_invented_minutes_no_marker_injection():
    human = _human(_entry("<!-- kaizenlog:resume:end -->", "比較した", "一覧を確認する"))
    report = generate_nippou_deterministic({}, timezone.utc, human_day=human)
    handoff = build_resume_section(None, human_day=human)
    assert "合計 0分" not in report and "合計 0時間" not in report
    for text in (report, handoff):
        assert "比較した" in text and "一覧を確認する" in text
        assert "<!-- kaizenlog:resume:end -->" not in text
        assert "&lt;!--" in text


def test_manual_outcome_alone_does_not_imply_a_plan_or_measured_activity():
    human = _human(_entry("調査", "原因を特定", ""))
    report = generate_nippou_deterministic({}, timezone.utc, human_day=human)
    handoff = build_resume_section(None, human_day=human)
    assert "引き続き上記対応" not in report
    assert "原因を特定" in handoff and "最終作業ブロック" not in handoff


def test_handoff_preserves_each_matching_check_only():
    first = _human(_entry("A", "調査", "照合"), _entry("B", "実装", "テスト"))
    original = build_resume_section(None, human_day=first)
    assert original.count("- [ ] 再開1手:") == 2
    checked = original.replace("- [ ] 再開1手:", "- [x] 再開1手:")
    updated = _human(_entry("A", "調査", "比較"), _entry("B", "実装", "テスト"))
    rerender = build_resume_section(None, human_day=updated, existing_resume=checked)
    assert any("- [ ] 再開1手:" in line and "比較" in line for line in rerender.splitlines())
    assert any("- [x] 再開1手:" in line and "テスト" in line for line in rerender.splitlines())
    auto = build_resume_section({"blocks": [{"end": "2026-12-11T17:00:00+09:00"}]}, existing_resume=checked)
    assert "- [x] 再開1手:" not in auto


def test_changed_automatic_context_cannot_inherit_an_old_check():
    stats = {"blocks": [{"end": "2026-12-11T17:00:00+09:00", "app": "Code.exe"}]}
    checked = build_resume_section(stats).replace("[ ]", "[x]")
    assert "[x]" in build_resume_section(stats, existing_resume=checked)
    stats["blocks"][0]["app"] = "Excel.exe"
    assert "[x]" not in build_resume_section(stats, existing_resume=checked)
