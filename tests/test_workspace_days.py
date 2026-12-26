"""A correction belongs to the original review day. A recheck belongs to today."""

from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from kaizenlog.config import Config
from kaizenlog.work_drafts import check_sources, make_drafts, snapshot
from kaizenlog.work_journal import preview_entry, save_entry
from kaizenlog.workspace import Board, Conflict

THEN = datetime(2026, 12, 24, 23, 59, 58, tzinfo=ZoneInfo("Asia/Tokyo"))
NOW = THEN + timedelta(seconds=3)


def test_pause_with_or_without_notes_is_one_update_to_the_same_task(tmp_path):
    board = Board(Config(vault_dir=tmp_path), now=lambda: THEN)
    before = board.resume(board.create("見積書の合計をチェック", next_step="添付を開く"))
    next_step = "次は値引き後の合計を原票と照合"
    paused = board.pause(before, next_step=next_step)
    assert paused.id == before.id and paused.status == "paused"
    assert paused.next_step == next_step and paused.revision == before.revision + 1
    assert board.pause(paused, next_step="  ") == paused
    active = Board(board.cfg, now=lambda: NOW).resume(paused)
    assert board.pause(active, next_step="").next_step == next_step
    assert len(board.tasks()) == 1


def test_one_line_review_commits_atomically_and_retains_full_title(tmp_path):
    board = Board(Config(vault_dir=tmp_path))
    before = board.create("確" * 260)
    with pytest.raises(ValueError):
        board.review(before, None, "pending")
    with pytest.raises(ValueError):
        board.review(before, None, "confirmed", result="無効\n改行")
    assert board.tasks() == (before,)
    reviewed = board.review(before, None, "confirmed")
    assert reviewed.revision == 2 and reviewed.id == before.id
    assert len(reviewed.checks) == 1 and reviewed.checks[0].label == before.title
    with pytest.raises(Conflict):
        board.review(before, None, "confirmed")
    with pytest.raises(ValueError):
        board.review(reviewed, None, "investigate")
    assert Board(board.cfg).tasks() == (reviewed,)
    assert snapshot(board).today_counts == (1, 0)


def test_even_a_verdict_correction_belongs_to_the_original_day(tmp_path):
    old = Board(Config(vault_dir=tmp_path), now=lambda: THEN)
    task = old.add_check(old.create("集計"), "原本と照合")
    key = task.checks[0].id
    task = old.review(task, key, "confirmed", result="集計は原票と一致", observed="一地", share=True)
    daily = make_drafts(old, task).daily
    path = save_entry(old.cfg, preview_entry(old.cfg, THEN.date(), daily))
    raw = path.read_bytes()
    board = Board(old.cfg, now=lambda: NOW)
    corrected = board.review(task, key, "confirmed", result=task.checks[0].result, observed="一致", share=True)
    assert corrected.updated_at == NOW and corrected.checks[0].checked_at == THEN.isoformat()
    assert snapshot(board).today_counts == (0, 0)
    assert "集計" not in make_drafts(board, corrected).daily
    fixed = board.review(corrected, key, "investigate", result="値引きの承認を確認中", share=True)
    assert fixed.checks[0].checked_at == THEN.isoformat()
    assert snapshot(board).today_counts == (0, 0)
    drafts = make_drafts(board, fixed)
    assert "値引き" not in drafts.daily
    assert "値引き" in drafts.previous_days[THEN.date()]
    assert "集計は原票と一致" not in drafts.previous_days[THEN.date()]
    assert path.read_bytes() == raw
    check_sources(board, drafts)
    again = board.review(fixed, key, "investigate", result=fixed.checks[0].result, share=True, recheck=True)
    assert again.event == "recheck" and again.checks[0].checked_at == NOW.isoformat()
    assert snapshot(board).today_counts == (0, 1)
    assert "値引き" in make_drafts(board, again).daily
    with pytest.raises(Conflict):
        check_sources(board, drafts)
    other = Board(board.cfg, now=lambda: NOW + timedelta(minutes=40))
    again = other.review(again, key, "confirmed", result="承認済み", share=True, recheck=True)
    assert snapshot(other).today_counts == (1, 0)
    report = make_drafts(other, again)
    assert "承認済み" in report.daily and "値引き" not in report.daily
    assert "値引き" in report.previous_days[THEN.date()]
    assert "再確認" in report.history and "訂正" in report.history
    assert THEN.date().isoformat() in report.history
    undone = other.review(again, key, "pending")
    assert snapshot(other).today_counts == (0, 0)
    assert "承認済み" not in make_drafts(other, undone).daily
    assert path.read_bytes() == raw


def test_past_day_rebuild_handles_cancel_and_does_not_revive_shared_text(tmp_path):
    old = Board(Config(vault_dir=tmp_path), now=lambda: THEN)
    a = old.review(old.create("A"), None, "confirmed", result="共有を撤回", share=True)
    b = old.review(old.create("B"), None, "investigate", result="誤登録", share=True)
    board = Board(old.cfg, now=lambda: NOW)
    board.review(a, a.checks[0].id, "confirmed", result="共有を撤回", share=False)
    board.review(b, b.checks[0].id, "pending")
    report = make_drafts(board, board.tasks()[0])
    previous = report.previous_days[THEN.date()]
    assert "共有を撤回" not in previous and "誤登録" not in previous
    assert "確認済み 1件" in previous
    assert snapshot(board).today_counts == (0, 0)


def test_legacy_correct_with_moved_date_does_not_restore_old_permission(tmp_path):
    board = Board(Config(vault_dir=tmp_path), now=lambda: THEN)
    task = board.review(board.create("架空の旧形式"), None, "confirmed", result="旧文", share=True)
    # RC3 could write a new checked_at for a typo. It had no recheck action.
    moved = replace(task.checks[0], observed="一字訂正", checked_at=NOW.isoformat(), share=False)
    later = Board(board.cfg, now=lambda: NOW)
    latest = later._change(task, "correct", checks=(moved,))
    before = board.path.read_bytes()
    days = Board(board.cfg, now=lambda: NOW + timedelta(days=1)).past_checks(NOW.date() + timedelta(days=1))
    assert sum(len(rows) for rows in days.values()) == 1
    assert not any(c.share for rows in days.values() for c in rows)
    assert board.tasks() == (latest,) and board.path.read_bytes() == before


def test_attachment_superseded_the_same_day_stays_out_of_that_report(tmp_path):
    board = Board(Config(vault_dir=tmp_path), now=lambda: THEN)
    path = tmp_path / "集計.csv"
    path.write_bytes(b"old")
    job = board.review(board.create(path=path), None, "confirmed", result="旧文", share=True)
    path.write_bytes(b"new")
    board.attach(job, path)
    assert snapshot(board).today_counts == (0, 0)
    assert not board.past_checks(NOW.date()).get(THEN.date())
