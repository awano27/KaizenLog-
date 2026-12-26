"""Undo a registration, erase a job completely, and keep text that was not saved yet."""

import pytest

from kaizenlog import work_unsaved
from kaizenlog.config import Config
from kaizenlog.work_drafts import make_drafts
from kaizenlog.work_report import remember
from kaizenlog.work_suggestions import choices, manage, remember as register
from kaizenlog.work_unsaved import Unsaved
from kaizenlog.workspace import Board, Conflict
from tests import test_workspace_home

desktop = test_workspace_home.desktop
settle = test_workspace_home.settle


def _open(desktop, tmp_path):
    view = desktop[0]
    view.workspace.start(Config(vault_dir=tmp_path))
    settle(view.workspace)
    return view, view.workspace


def _add(home, text):
    home.memo.insert(0, text)
    home.save_button.invoke()
    settle(home)


def _tables(board):
    with board._connection() as db:
        names = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {name: str(db.execute(f"SELECT * FROM {name}").fetchall()) for name in names}


def test_delete_erases_every_trace_of_one_job_only(tmp_path):
    board = Board(Config(vault_dir=tmp_path))
    other = board.add_check(board.create("残す作業", project="案件"), "合計が一致するか")
    register(board, other, other.checks[0].id, "project", "合計が一致するか")
    task = board.create("消したい秘密の作業名", project="案件")
    manage(board, task, choices(board, task)[0], "skip")
    task = board.review(task, None, "investigate", observed="消したい観測", follow_up="消したい手順")
    drafts = make_drafts(board, task)
    lines = drafts.work[drafts.source.day]
    remember(board, drafts.source.day, lines, {s.key for s in lines})
    assert all(task.id in _tables(board)[t] for t in ("events", "work_suggestion_skips", "work_report_choices"))
    board.delete(task)
    remember(board, drafts.source.day, lines, {s.key for s in lines})
    assert board.tasks() == (other,)
    assert not any(task.id in rows for rows in _tables(board).values())
    raw = board.path.read_bytes()
    assert "消したい".encode() not in raw and "残す作業".encode() in raw
    with pytest.raises(Conflict):
        board.resume(task)


def test_delete_from_an_outdated_window_changes_nothing(tmp_path):
    board = Board(Config(vault_dir=tmp_path))
    stale = board.create("作業")
    current = board.resume(stale)
    with pytest.raises(Conflict):
        board.delete(stale)
    assert board.tasks() == (current,)


def test_undo_returns_the_text_and_ends_with_the_next_change(desktop, tmp_path):
    _, home = _open(desktop, tmp_path)
    assert not home.undo_button.winfo_manager()
    _add(home, "まちがい入力")
    assert home.undo_button.winfo_manager()
    home.undo_button.invoke()
    settle(home)
    settle(home)
    assert not home.board.tasks() and home.memo.get() == "まちがい入力"
    assert not home.undo_button.winfo_manager()
    home.save_button.invoke()
    settle(home)
    home.resume_button.invoke()
    settle(home)
    assert not home.undo_button.winfo_manager() and len(home.board.tasks()) == 1


@pytest.mark.parametrize("approved", [True, False])
def test_delete_asks_first_and_also_drops_typed_text(desktop, tmp_path, monkeypatch, approved):
    _, home = _open(desktop, tmp_path)
    _add(home, "残す")
    _add(home, "消す")
    home.check_entry.insert(0, "消す作業の書きかけ")
    asked = []
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: (asked.append(a), approved)[1])
    home.edit_button.invoke()
    home.delete_button.invoke()
    settle(home)
    settle(home)
    assert len(asked) == 1 and "消す" in asked[0][1]
    assert [t.title for t in home.board.tasks()] == (["残す"] if approved else ["消す", "残す"])
    if not approved:
        for win in home.root.winfo_children():
            if win.winfo_class() == "Toplevel":
                win.destroy()
    assert home.confirm_close()
    assert bool(work_unsaved.load(home.board)) != approved


def test_unsaved_text_returns_after_closing(desktop, tmp_path):
    _, home = _open(desktop, tmp_path)
    _add(home, "見積")
    home.resume_button.invoke()
    settle(home)
    job = home.selected.id
    home.pause_entry.insert(0, "値引きを照合")
    home.memo.insert(0, "会議前の書きかけ")
    assert home.confirm_close()
    home.start(home.board.cfg)
    settle(home)
    assert home.memo.get() == "会議前の書きかけ" and home.pause_entry.get() == "値引きを照合"
    assert "書きかけ" in home.status["text"]
    home.resume_button.invoke()
    settle(home)
    home.save_button.invoke()
    settle(home)
    assert next(t for t in home.board.tasks() if t.id == job).next_step == "値引きを照合"
    assert not work_unsaved.load(home.board)
    assert not list(tmp_path.glob(".kaizenlog/*unsaved*"))


def test_closing_an_empty_home_creates_no_store_and_spares_another_window(desktop, tmp_path):
    _, home = _open(desktop, tmp_path)
    assert home.confirm_close() and not (tmp_path / ".kaizenlog").exists()
    work_unsaved.save(home.board, Unsaved("別の画面の書きかけ"))
    assert home.confirm_close()
    assert work_unsaved.load(home.board).memo == "別の画面の書きかけ"


def test_two_windows_do_not_erase_each_others_text(desktop, tmp_path):
    _, home = _open(desktop, tmp_path)
    home.memo.insert(0, "この画面の書きかけ")
    assert home.confirm_close()
    work_unsaved.save(home.board, Unsaved())
    assert home.confirm_close()
    assert work_unsaved.load(home.board).memo == "この画面の書きかけ"
    work_unsaved.save(home.board, Unsaved("別の画面の書きかけ"))
    home.memo.delete(0, "end")
    assert home.confirm_close()
    assert work_unsaved.load(home.board).memo == "別の画面の書きかけ"


def test_sample_text_is_not_kept(desktop):
    view, _ = desktop
    view.show_setup_entry()
    home = view.workspace
    home.try_sample_button.invoke()
    settle(home)
    home.memo.insert(0, "架空の書きかけ")
    assert home.confirm_close() and not work_unsaved.load(home.board)


@pytest.mark.parametrize("discard", [True, False])
def test_close_asks_only_if_the_text_cannot_be_kept(desktop, tmp_path, monkeypatch, discard):
    view, home = _open(desktop, tmp_path)
    home.memo.insert(0, "書きかけ")

    def refuse(*_):
        raise PermissionError

    monkeypatch.setattr(work_unsaved, "save", refuse)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: discard)
    view.on_close()
    assert bool(home.root.winfo_exists()) != discard


@pytest.mark.parametrize("raw", ["", "{", "[]", '{"memo": 1, "next_steps": {}, "checks": {}}', '{"memo": ""}'])
def test_a_damaged_file_does_not_block_the_home(tmp_path, raw):
    board = Board(Config(vault_dir=tmp_path))
    task = board.create("作業")
    board.path.with_name("home-unsaved.json").write_text(raw, encoding="utf-8")
    assert not work_unsaved.load(board) and board.tasks() == (task,)
