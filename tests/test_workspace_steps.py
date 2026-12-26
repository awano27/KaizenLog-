"""Previous-version procedures are explicit and never carry evidence or permission."""

import sqlite3
from pathlib import Path

import pytest

from kaizenlog.config import Config
from kaizenlog.work_drafts import make_drafts
from kaizenlog.workspace import Board, Conflict
from tests import test_workspace_home

desktop = test_workspace_home.desktop
settle = test_workspace_home.settle


def example(tmp_path):
    board = Board(Config(vault_dir=tmp_path))
    path = tmp_path / "会員.csv"
    path.write_bytes(b"v1")
    task = board.create("会員情報の出力", project="登録", path=path, next_step="別の作業メモ")
    for title, step in (("先頭ゼロ", "取込列を文字列にして比較する"), ("日付", "日付の書式を確認")):
        task = board.add_check(task, title)
        task = board.review(
            task, task.checks[-1].id, "investigate", follow_up=step, observed="00127",
            result="以前の結果", share=True, request="以前の依頼",
        )
    path.write_bytes(b"v2")
    return board, task, path


def test_batch_add_only_selected_unique_questions_and_validate_in_transaction(tmp_path):
    board = Board(Config(vault_dir=tmp_path))
    task = board.add_check(board.create("見積書"), "単価")
    with pytest.raises(ValueError):
        board.add_checks(task, ["単価", " "])
    assert board.tasks() == (task,)
    approved = []

    def check(db):
        approved.append(db.in_transaction)

    added = board.add_checks(task, ["単価", " 数量 ", "数量", "値引き"], validate=check)
    assert approved == [True]
    assert added.revision == task.revision + 1
    assert [c.label for c in added.checks] == ["単価", "数量", "値引き"]
    assert all(c.state == "pending" and not c.share for c in added.checks)
    with pytest.raises(ValueError, match="既に"):
        board.add_checks(added, ["単価"])

    def expired(db):
        raise Conflict("候補が休止中")

    with pytest.raises(Conflict):
        board.add_checks(added, ["取り消した項目"], validate=expired)
    assert board.tasks() == (added,)
    with pytest.raises(Conflict):
        board.add_checks(task, ["衝突"])


def test_reuse_is_local_opt_in_per_check_and_version(tmp_path):
    from kaizenlog.work_steps import previous_steps, use_steps

    board, old, path = example(tmp_path)
    assert board.inspect(old) == "changed"
    before = previous_steps(board, old, changed=True)
    assert [s.instruction for s in before] == [c.follow_up for c in old.checks]
    assert not any(s.selected for s in before)
    task = board.attach(old, path)
    first, second = previous_steps(board, task)
    assert not first.selected and not second.selected
    assert "取込列" not in make_drafts(board, task).handoff
    used = use_steps(board, task, (first.check_id,))
    assert used.revision == task.revision + 1 and used.next_step == task.next_step
    assert used.checks == task.checks and all(
        c.state == "pending" and not (c.checked_at or c.observed or c.share or c.result or c.request)
        for c in used.checks
    )
    reopened = Board(board.cfg)
    assert reopened.tasks() == (used,)
    assert [s.selected for s in previous_steps(reopened, used)] == [True, False]
    report = make_drafts(reopened, used)
    assert first.instruction in report.handoff and second.instruction not in report.handoff
    assert "別の作業メモ" in report.handoff
    assert all(value not in report.handoff + report.daily + report.request
               for value in ("以前の結果", "以前の依頼", "00127"))
    assert first.instruction not in report.daily + report.request
    assert use_steps(board, used, (first.check_id,)) == used
    with pytest.raises(Conflict):
        use_steps(board, task, (second.check_id,))
    # The next revision can reference a deliberately adopted instruction,
    # but the choice always starts unchecked again.
    path.write_bytes(b"v3")
    third = board.attach(used, path)
    (option,) = previous_steps(board, third)
    assert option.instruction == first.instruction and not option.selected
    assert first.instruction not in make_drafts(board, third).handoff
    adopted = use_steps(board, third, (option.check_id,))
    cleared = use_steps(board, adopted, ())
    assert not previous_steps(board, cleared)[0].selected
    assert first.instruction not in make_drafts(board, cleared).handoff
    assert Board(board.cfg).history(old.id)[-1].event == "create"


def test_previous_procedures_are_not_copied_from_another_task_or_project(tmp_path):
    from kaizenlog.work_steps import previous_steps, use_steps

    board, old, path = example(tmp_path)
    task = board.attach(old, path)
    unrelated = board.create("別の仕事", path=path, project=task.project)
    assert not previous_steps(board, unrelated)
    with pytest.raises(ValueError):
        use_steps(board, unrelated, (task.checks[0].id,))
    moved = board.edit(task, project="無関係")
    assert not previous_steps(board, moved)
    assert "取込列" not in make_drafts(board, moved).handoff


def test_newer_file_and_failed_save_leave_no_partial_step_links(tmp_path):
    from kaizenlog.work_steps import previous_steps, use_steps

    board, old, path = example(tmp_path)
    task = board.attach(old, path)
    key = task.checks[0].id
    with pytest.raises(ValueError):
        use_steps(board, task, ("other",))
    Path(task.target).write_bytes(b"third")
    with pytest.raises(Conflict):
        use_steps(board, task, (key,))
    assert board.tasks() == (task,)
    with sqlite3.connect(board.path) as db:
        assert db.execute("pragma user_version").fetchone() == (1,)
        assert db.execute("select name from sqlite_master where type='table'").fetchall() == [("events",)]
    db.close()
    assert not any(s.selected for s in previous_steps(board, task))


def test_pick_only_one_instruction_through_the_real_home(desktop, tmp_path, monkeypatch):
    home = desktop[0].workspace
    board, old, _ = example(tmp_path)
    home.start(board.cfg)
    settle(home)
    home.steps_button.invoke()
    assert not home.step_picker.boxes
    home.step_picker.back.invoke()
    assert board.tasks() == (old,)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda **kw: True)
    home.version_button.invoke()
    settle(home)
    new = home.selected
    assert not any(s.selected for s in home.step_options)
    home.steps_button.invoke()
    picker = home.step_picker
    assert str(picker.apply["state"]) == "disabled"
    picker.boxes[new.checks[0].id].invoke()
    picker.back.invoke()
    assert board.tasks() == (new,)
    home.steps_button.invoke()
    picker = home.step_picker
    picker.boxes[new.checks[1].id].invoke()
    picker.apply.invoke()
    settle(home)
    assert [option.selected for option in home.step_options] == [False, True]
    assert home.selected.checks == new.checks
    home.draft_buttons["handoff"].invoke()
    settle(home)
    assert "日付の書式" in home.drafts.value() and "取込列" not in home.drafts.value()
    home.drafts.win.destroy()
