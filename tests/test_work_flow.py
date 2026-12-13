"""Cross-day acceptance tests. No ActivityWatch, model, real notes or external settings."""

from datetime import date
from pathlib import Path

import pytest

from kaizenlog import cli, home_service, work_service
from kaizenlog.config import Config
from kaizenlog.human_input import HumanOperation, apply_human_operation, load_human_day
from kaizenlog.journal_service import execute_report_no_llm, preview_report_no_llm
from kaizenlog.vault import DailyNoteStore, HUMAN_INPUT_MARKER, NIPPOU_MARKER, extract_section
from kaizenlog.work_history import load_work_history, work_items
from kaizenlog.work_service import finish_operation, resume_operation, save_work


FRI = date(2026, 12, 11)
MON = date(2026, 12, 14)


@pytest.fixture
def cfg(tmp_path):
    return Config(vault_dir=tmp_path, daily_notes_dir="Daily", daily_note_format="YYYY/MM/DD")


def finish(cfg, project="CSV", outcome="文字化けを再現", plan="BOMを確認", day=FRI):
    return save_work(cfg, finish_operation(day, project, outcome, plan),
                     expected_revision=load_human_day(cfg, day).revision)


def cancel(cfg, day, op_id):
    revision = load_human_day(cfg, day).revision
    op = HumanOperation(f"cancel-{revision}", day, "cancel", {}, None, op_id)
    assert apply_human_operation(cfg, day, op, expected_revision=revision).status == "saved"


def test_manual_finish_project_report_resume_and_month(cfg, capsys):
    before = home_service.load_home_snapshot(cfg, MON)
    assert not before.work.pending()
    assert not list(cfg.vault_dir.iterdir())
    result = finish(cfg)
    assert result.status == "saved", result
    store = DailyNoteStore(cfg)
    note = store.read(FRI)
    assert "BOMを確認" in extract_section(note, HUMAN_INPUT_MARKER)
    assert "文字化けを再現" in extract_section(note, NIPPOU_MARKER)
    assert "合計 0" not in result.report
    assert not cfg.stats_path.exists()
    assert store.read(MON) is None
    assert finish(cfg).status == "saved"
    assert load_human_day(cfg, FRI).revision == 1
    snap = home_service.load_home_snapshot(cfg, MON)
    item, = snap.work.pending()
    assert item.day == FRI and item.outcome == "文字化けを再現"
    assert not load_work_history(cfg, FRI).pending()
    resume = resume_operation(MON, item)
    assert save_work(cfg, resume, expected_revision=0).status == "saved"
    assert not load_work_history(cfg, MON).pending()
    assert "再開" in store.read(MON)
    assert not cfg.memory_path.exists()
    cli.cmd_monthly(cfg, month="2026-12")
    body = capsys.readouterr().out
    assert all(s in body for s in ["CSV", "文字化けを再現", "BOMを確認", "再開", "未計測"])
    cancel(cfg, MON, resume.operation_id)
    assert load_work_history(cfg, MON).pending() == (item,)


def test_revision_project_isolation_and_stale_resume(cfg):
    finish(cfg)
    previous, = load_work_history(cfg, MON).pending()
    finish(cfg, "検索", "対象を特定", "索引を確認")
    finish(cfg, "CSV", "検証完了", "")
    assert save_work(cfg, resume_operation(MON, previous), expected_revision=0).status == "stale"
    history = load_work_history(cfg, MON)
    assert [row.project for row in history.pending()] == ["検索"]
    assert "索引" not in history.render("CSV")
    assert "検証完了" in history.render("CSV")
    assert len(work_items(load_human_day(cfg, FRI))) == 2
    assert save_work(cfg, finish_operation(FRI, "", "古い入力", ""), expected_revision=0).status == "conflict"
    cancel(cfg, FRI, history.items[0].operation_id)
    assert previous in load_work_history(cfg, MON).pending()
    finish(cfg, "未来", "対象外", "除外", date(2026, 12, 16))
    assert "未来" not in load_work_history(cfg, MON).render()


def test_completed_improvement_remains_in_history_but_is_not_a_resume_candidate(cfg):
    from kaizenlog.memory import MemoryEntry, append_entries, mark_entry_done

    action = MemoryEntry("KZN-20261211-001", FRI.isoformat(), "先に確認条件を整理する")
    append_entries(cfg.memory_path, [action])
    op = HumanOperation("choice", FRI, "next_action",
                        {"text": action.action, "source": "kzn", "source_id": action.id}, None, None)
    assert apply_human_operation(cfg, FRI, op, expected_revision=0).status == "saved"
    assert load_work_history(cfg, MON).pending()[0].source_id == action.id
    append_entries(cfg.memory_path, [mark_entry_done(action, FRI)])
    history = load_work_history(cfg, MON)
    assert not history.pending()
    assert action.action in history.render()


def test_replacing_legacy_plan_prevents_completing_obsolete_selection(cfg):
    from kaizenlog.memory import MemoryEntry, append_entries

    action = MemoryEntry("KZN-20261211-001", FRI.isoformat(), "以前の改善候補")
    append_entries(cfg.memory_path, [action])
    op = HumanOperation("choice", FRI, "next_action",
                        {"text": action.action, "source": "kzn", "source_id": action.id}, None, None)
    assert apply_human_operation(cfg, FRI, op, expected_revision=0).status == "saved"
    assert finish(cfg, project="").status == "saved"
    assert not any(a.completable for a in home_service.load_home_snapshot(cfg, FRI).next_actions)
    assert load_work_history(cfg, MON).pending()[0].next_action == "BOMを確認"


def test_preserve_handwriting_and_reject_external_edit(cfg):
    store = DailyNoteStore(cfg)
    path = store.write_section(FRI, "kaizenlog:activity", "計測")
    path.write_bytes(path.read_bytes() + "# 手書き\r\n".encode())
    assert finish(cfg).status == "saved"
    raw = path.read_bytes()
    assert "# 手書き\r\n".encode() in raw
    edited = raw.replace("文字化けを再現".encode(), "手で変更".encode())
    path.write_bytes(edited)
    result = finish(cfg, outcome="再確認")
    assert result.status == "partial_failure"
    assert path.read_bytes() == edited
    assert work_items(load_human_day(cfg, FRI))[0].outcome == "再確認"


def test_manual_report_detects_changes_and_keeps_stats_absent(cfg):
    finish(cfg)
    preview = preview_report_no_llm(cfg, FRI)
    assert preview.status == "ready" and preview.provider_probe_count == 0
    finish(cfg, outcome="修正済み")
    assert execute_report_no_llm(cfg, preview).status == "conflict"
    assert not cfg.stats_path.exists()


def test_report_write_failure_is_recoverable(cfg, monkeypatch):
    from types import SimpleNamespace
    with monkeypatch.context() as patch:
        patch.setattr(work_service, "execute_report_no_llm",
                      lambda *_: SimpleNamespace(status="failed", error="競合"))
        result = finish(cfg)
        assert result.status == "partial_failure" and "競合" in result.reason
    assert finish(cfg).status == "saved"
    assert load_human_day(cfg, FRI).revision == 1


@pytest.mark.parametrize("project,outcome,plan", [
    ("A", "", ""), ("x" * 241, "ok", ""), ("", "a\nb", ""), ("", "", "あ" * 167),
])
def test_invalid_work_never_creates_a_daily_record(cfg, project, outcome, plan):
    assert finish(cfg, project, outcome, plan).status == "invalid"
    assert not list(cfg.vault_dir.iterdir())


def test_cli_preview_and_explicit_saves(cfg, monkeypatch, capsys):
    monkeypatch.setattr(cli, "find_config_file", lambda *_: Path("demo.toml"))
    monkeypatch.setattr(cli, "load_config", lambda *_: cfg)
    def run(*args):
        return cli.main(["work", *args])
    friday = ["finish", "--project", "CSV", "--date", str(FRI), "--outcome", "再現", "--next", "検証"]
    assert run(*friday) == 0
    assert run("review", "--date", str(MON)) == 0
    assert run("history", "--date", str(MON)) == 0
    assert not list(cfg.vault_dir.iterdir())
    assert run(*friday, "--write") == 0
    assert run("resume", "--date", str(MON)) == 0
    assert load_human_day(cfg, MON).status == "missing"
    assert run("resume", "--date", str(MON), "--write") == 0
    assert run("keep", "先に再現する", "--date", str(MON), "--write") == 0
    capsys.readouterr()
    assert run("review", "--date", str(MON)) == 0
    assert "先に再現する" in capsys.readouterr().out
    assert not load_work_history(cfg, FRI).rules
    assert "先に再現する" not in preview_report_no_llm(cfg, MON).snapshot.rendered_markdown
    assert run("history", "--project", "CSV", "--date", str(MON)) == 0
    assert "再開" in capsys.readouterr().out
    cli.cmd_report(cfg, FRI, use_llm=False, write=False)
    assert "検証" in capsys.readouterr().out
