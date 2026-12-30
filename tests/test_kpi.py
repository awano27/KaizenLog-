"""北極星KPIの自己計測: 計測値・計測不能の表示と読み取り専用性を固定する。"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from kaizenlog import cli, kpi
from kaizenlog.config import AIWorkConfig, Config
from kaizenlog.weekly_context import render_weekly_context, weekly_review_path, write_weekly_context
from kaizenlog.vault import WEEKLY_CONTEXT_MARKER

AS_OF = date(2026, 12, 29)  # 窓は 12-28 まで（昨日が最終日）


@pytest.fixture
def cfg(tmp_path) -> Config:
    vault = tmp_path / "vault"
    vault.mkdir()
    return Config(vault_dir=vault, aiwork=AIWorkConfig(enabled=False))


def _write_config(tmp_path: Path, cfg: Config) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(
        f"[general]\nvault_dir = '{cfg.vault_dir.as_posix()}'\n"
        "[aiwork]\nenabled = false\n",
        encoding="utf-8",
    )
    return path


def _note(cfg: Config, day: date, *, box: str | None) -> None:
    """box=None なら決算カード無し。'- [x] 採用' なら記入済み、'- [ ] 採用' なら未記入。"""
    path = cfg.daily_notes_path / f"{day.isoformat()}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "# 日次\n\n"
    if box is not None:
        body += f"<!-- kaizenlog:decision:start -->\n{box}\n<!-- kaizenlog:decision:end -->\n"
    path.write_text(body, encoding="utf-8")


def _write_jsonl(path: Path, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [r if isinstance(r, str) else json.dumps(r, ensure_ascii=False) for r in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _suggestions(cfg: Config, rows: list) -> None:
    _write_jsonl(cfg.memory_path / "suggestions.jsonl", rows)


def _proposed(n: int) -> list[dict]:
    return [
        {"id": f"KZN-20261201-{i:03d}", "date": "2026-12-01", "action": f"a{i}", "status": "proposed"}
        for i in range(1, n + 1)
    ]


def _report_text(cfg: Config) -> str:
    return kpi.format_kpi_report(kpi.compute_kpi(cfg, AS_OF))


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    } | {
        "DIR:" + p.relative_to(root).as_posix(): b""
        for p in sorted(root.rglob("*"))
        if p.is_dir()
    }


def test_decision_rate_is_two_of_five_days(cfg):
    for day, box in [
        (date(2026, 12, 22), "- [ ] 採用"),
        (date(2026, 12, 23), "- [ ] 採用"),
        (date(2026, 12, 24), "- [x] 採用"),
        (date(2026, 12, 25), "- [ ] 採用"),
        (date(2026, 12, 26), "- [x] 採用"),
    ]:
        _note(cfg, day, box=box)
    _note(cfg, date(2026, 12, 27), box=None)
    text = _report_text(cfg)
    assert "- 直近7日: 2/5日（40%）" in text


def test_decision_zero_denominator_is_unmeasurable_not_zero(cfg):
    _note(cfg, date(2026, 12, 27), box=None)
    text = _report_text(cfg)
    assert "- 直近7日: 計測不能（提示なし）" in text
    assert "0%" not in text


def test_decision_unreadable_note_is_counted_and_shown(cfg, monkeypatch):
    for day in (date(2026, 12, 22), date(2026, 12, 23), date(2026, 12, 25), date(2026, 12, 26)):
        _note(cfg, day, box="- [x] 採用" if day.day == 22 else "- [ ] 採用")
    _note(cfg, date(2026, 12, 24), box="- [x] 採用")
    real = kpi.read_text_preserve_newlines

    def fake(path):
        if path.name == "2026-12-24.md":
            raise OSError("denied")
        return real(path)

    monkeypatch.setattr(kpi, "read_text_preserve_newlines", fake)
    assert "- 直近7日: 1/4日（25%）（読めなかったノート1日）" in _report_text(cfg)


def test_actions_zero_of_twenty_six_is_shown(cfg):
    rows = _proposed(26) + [
        {"id": "KZN-20261201-901", "date": "2026-12-01", "action": "x", "status": "superseded"},
        {"id": "KZN-20261201-902", "date": "2026-12-01", "action": "y", "status": "superseded"},
    ]
    _suggestions(cfg, rows)
    text = _report_text(cfg)
    assert "累計: 0/26（done / 総件数。superseded は除外）" in text
    assert "終端内訳: unmeasurable 0・graduated 0・retired 0" in text


def test_actions_missing_ledger_is_stated_not_zero(cfg):
    text = _report_text(cfg)
    assert "- 台帳なし（suggestions.jsonl が見つかりません）" in text
    assert "累計" not in text


def test_actions_unreadable_ledger_is_unmeasurable(cfg, monkeypatch):
    _suggestions(cfg, _proposed(1))
    real = Path.read_text

    def fake(self, *args, **kwargs):
        if self.name == "suggestions.jsonl":
            raise OSError("denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fake)
    assert "- 計測不能（読み取り失敗: suggestions.jsonl）" in _report_text(cfg)


def test_actions_corrupted_line_is_counted_and_shown(cfg):
    rows = _proposed(2) + ["{broken json", "[1, 2]"]
    _suggestions(cfg, rows)
    text = _report_text(cfg)
    assert "累計: 0/2（" in text
    assert "- 不正行: 2行（読み飛ばし）" in text


def test_actions_window_done_uses_sync_date_and_undated_is_unmeasurable(cfg):
    rows = [
        {"id": "KZN-20261201-001", "date": "2026-12-01", "action": "a", "status": "done", "done_date": "2026-12-25"},
        {"id": "KZN-20261201-002", "date": "2026-12-01", "action": "b", "status": "done"},
    ]
    _suggestions(cfg, rows)
    assert "- 直近7日の窓内遷移は計測不能（遷移日未記録 1件）" in _report_text(cfg)
    rows[1]["done_date"] = "2026-12-26"
    _suggestions(cfg, rows)
    text = _report_text(cfg)
    assert "累計: 2/2（" in text
    assert "- 直近7日の窓内に同期された完了: 2件" in text
    assert "（done_date は台帳に同期された日。チェックした日ではない）" in text


def test_learning_loop_missing_ledgers(cfg):
    text = _report_text(cfg)
    assert "- 較正: 計測不能（記録なし）" in text
    assert "- 風化（decay_ledger）: 台帳なし" in text
    assert "- コーチ検証（coach_ledger）: 台帳なし" in text


def test_learning_loop_empty_ledgers_are_not_fired(cfg):
    _write_jsonl(cfg.memory_path / "decay_ledger.jsonl", [])
    _write_jsonl(
        cfg.memory_path / "coach_ledger.jsonl",
        [{"id": "CCH-20261201-001", "applied_on": "2026-12-01", "status": "watching"}],
    )
    text = _report_text(cfg)
    assert "- 風化（decay_ledger）: 未発火" in text
    assert "- コーチ検証（coach_ledger）: 未発火" in text


def test_learning_loop_last_fire_dates(cfg):
    _write_jsonl(
        cfg.memory_path / "decay_ledger.jsonl",
        [
            {"date": "2026-12-10", "kind": "kzn", "ref_id": "KZN-1", "detail": "d", "evidence": "e"},
            {"date": "2026-12-12", "kind": "prm", "ref_id": "PRM-1", "detail": "d", "evidence": "e"},
        ],
    )
    _write_jsonl(
        cfg.memory_path / "coach_ledger.jsonl",
        [
            {"id": "CCH-20261201-001", "applied_on": "2026-12-01", "status": "watching"},
            {"id": "CCH-20261201-001", "applied_on": "2026-12-01", "status": "pass", "verdict_date": "2026-12-20"},
            {"id": "CCH-20261201-002", "applied_on": "2026-12-02", "status": "unmeasurable", "verdict_date": "2026-12-21"},
        ],
    )
    text = _report_text(cfg)
    assert "- 風化（decay_ledger）: 最終発火 2026-12-12" in text
    assert "- コーチ検証（coach_ledger）: 最終発火 2026-12-20" in text


def test_learning_loop_corrupted_jsonl_is_shown(cfg):
    _write_jsonl(
        cfg.memory_path / "decay_ledger.jsonl",
        ["not json", {"date": "2026-12-10", "kind": "kzn", "ref_id": "KZN-1", "detail": "d", "evidence": "e"}],
    )
    text = _report_text(cfg)
    assert "- 風化（decay_ledger）: 最終発火 2026-12-10（不正行1行）" in text


def test_unreadable_decay_ledger_is_not_zero(cfg, monkeypatch):
    _write_jsonl(cfg.memory_path / "decay_ledger.jsonl", [])
    real = Path.read_text

    def fake(self, *args, **kwargs):
        if self.name == "decay_ledger.jsonl":
            raise OSError("denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fake)
    assert "- 風化（decay_ledger）: 計測不能（読み取り失敗）" in _report_text(cfg)


def test_weekly_section_is_composed_into_weekly_context(cfg):
    report = kpi.compute_kpi(cfg, date(2026, 12, 28))
    section = kpi.format_kpi_weekly_section(report)
    assert section.startswith("## 北極星KPI（自己計測）")
    body = render_weekly_context(
        cfg.stats_path, cfg.memory_path, cfg.experiments_path,
        date(2026, 12, 21), kpi_sec=section,
    )
    assert section in body
    assert "## 北極星KPI（自己計測）" not in render_weekly_context(
        cfg.stats_path, cfg.memory_path, cfg.experiments_path, date(2026, 12, 21),
    )


@pytest.fixture
def isolated_cli(cfg, tmp_path, monkeypatch):
    config_path = _write_config(tmp_path, cfg)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        cli, "available_adapters",
        lambda *a, **k: pytest.fail("kpi test must not collect telemetry"),
    )
    return config_path


def test_kpi_command_prints_and_changes_no_bytes(cfg, tmp_path, isolated_cli, capsys):
    _note(cfg, date(2026, 12, 24), box="- [x] 採用")
    _note(cfg, date(2026, 12, 25), box="- [ ] 採用")
    _suggestions(cfg, _proposed(3))
    _write_jsonl(cfg.memory_path / "coach_ledger.jsonl", ["broken"])
    before = _snapshot(tmp_path)
    assert cli.main(["--config", str(isolated_cli), "kpi", "--date", "2026-12-29"]) == 0
    out = capsys.readouterr().out
    assert "北極星KPI（基準日 2026-12-29、窓は前日まで）" in out
    assert "- 直近7日: 1/2日（50%）" in out
    assert "累計: 0/3（" in out
    assert "- コーチ検証（coach_ledger）: 未発火（不正行1行）" in out
    assert _snapshot(tmp_path) == before


def test_kpi_command_on_missing_vault_creates_nothing(tmp_path, isolated_cli, capsys):
    vault = tmp_path / "vault"
    before = _snapshot(tmp_path)
    assert cli.main(["--config", str(isolated_cli), "kpi", "--date", "2026-12-29"]) == 0
    assert "- 台帳なし（suggestions.jsonl が見つかりません）" in capsys.readouterr().out
    assert _snapshot(tmp_path) == before
    assert not (vault / ".kaizenlog").exists()


def test_weekly_write_leaves_bytes_outside_region_unchanged(cfg):
    week_start = date(2026, 12, 21)
    path = weekly_review_path(cfg.daily_notes_path, week_start)
    path.parent.mkdir(parents=True, exist_ok=True)
    head = "---\ntitle: x\n---\n\n# 手書きの前置き\n\n"
    tail = "\n\n# 手書きの末尾\n"
    region = f"<!-- {WEEKLY_CONTEXT_MARKER}:start -->\nold\n<!-- {WEEKLY_CONTEXT_MARKER}:end -->"
    path.write_text(head + region + tail, encoding="utf-8", newline="\n")
    _note(cfg, date(2026, 12, 24), box="- [x] 採用")
    section = kpi.format_kpi_weekly_section(kpi.compute_kpi(cfg, date(2026, 12, 29)))
    body = render_weekly_context(
        cfg.stats_path, cfg.memory_path, cfg.experiments_path, week_start, kpi_sec=section,
    )
    write_weekly_context(cfg.daily_notes_path, body, week_start)
    after = path.read_text(encoding="utf-8")
    assert after.startswith(head)
    assert after.endswith(tail)
    assert "## 北極星KPI（自己計測）" in after
    assert "- 直近7日: 1/1日（100%）" in after


def test_fully_corrupted_suggestions_are_not_reported_as_no_proposals(tmp_path: Path):
    (tmp_path / "suggestions.jsonl").write_text("{broken\n[1]\n", encoding="utf-8")
    report = kpi.KpiReport(
        as_of=date(2026, 1, 5),
        decision=(),
        actions=kpi.measure_actions(tmp_path, {7: ("2025-12-29", "2026-01-04"), 28: ("2025-12-08", "2026-01-04")}),
        decay=kpi.measure_decay(tmp_path),
        coach=kpi.measure_coach(tmp_path),
    )
    text = kpi.format_kpi_report(report)
    assert "計測不能（読める提案なし）" in text
    assert "不正行: 2行" in text
    assert "2026-01-04 まで" in kpi.format_kpi_weekly_section(report)


def test_verdict_only_card_is_not_a_missed_answer(cfg):
    _note(cfg, date(2026, 12, 24), box="昨日の確定判定: KZN-20261201-001 ✅PASS")
    assert "- 直近7日: 計測不能（提示なし）" in _report_text(cfg)


@pytest.mark.parametrize("bad", [20261225, "2026/12/25", "20261225", ["2026-12-25"]])
def test_done_with_invalid_date_is_unmeasurable(cfg, bad):
    _suggestions(cfg, [{"id": "KZN-20261201-001", "date": "2026-12-01", "action": "a", "status": "done", "done_date": bad}])
    assert "- 直近7日の窓内遷移は計測不能（遷移日未記録 1件）" in _report_text(cfg)


def test_weekly_command_measures_a_past_week_up_to_its_sunday(cfg, isolated_cli, capsys):
    _note(cfg, date(2026, 1, 11), box="- [x] 採用")
    _note(cfg, date(2026, 1, 12), box="- [ ] 採用")
    assert cli.main(["--config", str(isolated_cli), "weekly-context", "--week", "2026-W02"]) == 0
    out = capsys.readouterr().out
    assert "窓は 2026-01-11 まで" in out
    assert "- 直近7日: 1/1日（100%）" in out
