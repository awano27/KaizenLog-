"""Work moved on a day is offered for the daily report, and enters only when picked."""

import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from kaizenlog.config import Config, PrivacyConfig
from kaizenlog.work_drafts import make_drafts
from kaizenlog.work_journal import preview_entry, save_entry
from kaizenlog.work_report import NOTHING, remember, revise, work_lines
from kaizenlog.workspace import Board
from tests import test_workspace_home

desktop = test_workspace_home.desktop
settle = test_workspace_home.settle
THEN = datetime(2026, 12, 24, 18, 0, tzinfo=ZoneInfo("Asia/Tokyo"))


def _texts(drafts, day):
    return [line.text for line in drafts.work.get(day, ())]


def test_work_without_checks_is_offered_but_never_added_by_itself(tmp_path):
    board = Board(Config(vault_dir=tmp_path))
    board.complete(board.resume(board.create("経費精算")))
    task = board.pause(board.resume(board.create("提案の構成を作成")), next_step="目次を直す")
    drafts = make_drafts(board, task)
    day = drafts.source.day
    assert drafts.daily == "確認結果はありません。"
    assert _texts(drafts, day) == ["完了　経費精算。", "途中　提案の構成を作成。", "次の予定　目次を直す。"]
    keys = {s.key for s in drafts.work[day] if s.kind == "work"}
    assert drafts.report(day, keys) == "完了　経費精算。\n途中　提案の構成を作成。"


def test_each_day_shows_its_own_progress_and_a_typo_fix_is_not_work(tmp_path):
    old = Board(Config(vault_dir=tmp_path), now=lambda: THEN)
    task = old.pause(old.resume(old.create("提案の溝成")), next_step="目次を直す")
    checked = old.review(old.create("別件"), None, "confirmed", observed="一地")
    today = Board(old.cfg, now=lambda: THEN + timedelta(days=1))
    today.edit(task, title="提案の構成")
    today.review(checked, checked.checks[0].id, "confirmed", observed="一致")
    drafts = make_drafts(today, today.tasks()[0])
    assert drafts.source.day not in drafts.work
    assert _texts(drafts, THEN.date()) == ["途中　提案の構成。", "次の予定　目次を直す。", "途中　別件。"]
    task = next(t for t in today.tasks() if t.id == task.id)
    drafts = make_drafts(today, today.complete(today.resume(task)))
    assert _texts(drafts, drafts.source.day) == ["完了　提案の構成。"]
    assert _texts(drafts, THEN.date())[0] == "途中　提案の構成。"


@pytest.mark.parametrize("title", ["会員番号00127の照合", "架空の社名の見積"])
def test_a_private_title_cannot_be_picked(tmp_path, title):
    board = Board(Config(vault_dir=tmp_path, privacy=PrivacyConfig(redact_patterns=["架空の社名"])))
    drafts = make_drafts(board, board.create(title))
    (line,) = drafts.work[drafts.source.day]
    assert line.masked
    assert title not in drafts.report(drafts.source.day, {line.key})


@pytest.mark.parametrize(
    "text, before, after, expected",
    [
        ("なし", "なし", "途中　A。", "途中　A。"),
        ("確認済み 1件。\n自分の追記", "確認済み 1件。", "途中　A。\n確認済み 1件。", "途中　A。\n確認済み 1件。\n自分の追記"),
        ("途中　A。\n追記", "途中　A。", "途中　A。\n途中　B。", "途中　A。\n途中　B。\n追記"),
        ("途中　A。\n追記", "途中　A。", NOTHING, "追記"),
        ("途中　A。\n追記\n途中　A。", "途中　A。", NOTHING, "追記\n途中　A。"),
        ("Aを書き直した文\n追記", "途中　A。\n確認済み 1件。", "確認済み 1件。", "Aを書き直した文\n追記"),
    ],
)
def test_changing_the_selection_keeps_what_the_user_wrote(text, before, after, expected):
    assert revise(text, before, after) == expected


def test_a_saved_selection_follows_progress_but_not_new_wording(tmp_path):
    board = Board(Config(vault_dir=tmp_path))
    task = board.pause(board.resume(board.create("提案の構成")), next_step="目次を直す")
    drafts = make_drafts(board, task)
    day, lines = drafts.source.day, drafts.work[drafts.source.day]
    text = drafts.report(day, {s.key for s in lines})
    preview = preview_entry(board.cfg, day, text + "\n本人の追記", generated=text)
    path = save_entry(board.cfg, preview)
    remember(board, day, lines, {s.key for s in lines})
    task = board.pause(board.resume(task), next_step="未公開の相手に送る")
    assert make_drafts(board, task).daily == "途中　提案の構成。"
    drafts = make_drafts(board, board.complete(task))
    assert drafts.daily == "完了　提案の構成。"
    again = preview_entry(board.cfg, day, drafts.daily, generated=drafts.daily)
    save_entry(board.cfg, again, choice="keep")
    note = path.read_text(encoding="utf-8")
    assert "完了　提案の構成。" in note and "本人の追記" in note
    assert "途中　提案の構成。" not in note and "未公開" not in note
    renamed = board.edit(board.tasks()[0], title="別の名前")
    assert make_drafts(board, renamed).daily == "確認結果はありません。"


def test_a_job_registered_meanwhile_waits_for_the_next_draft(tmp_path):
    board = Board(Config(vault_dir=tmp_path))
    before = (board.create("先の作業"),)
    board.create("後の作業")
    ((line,),) = work_lines(board, before, str).values()
    assert line.source == "先の作業"


def test_a_written_note_is_reported_even_if_the_ticks_are_not_remembered(desktop, tmp_path, monkeypatch):
    home = desktop[0].workspace
    board = Board(Config(vault_dir=tmp_path))
    board.create("提案")
    home.start(board.cfg)
    settle(home)
    home.draft_buttons["daily"].invoke()
    settle(home)
    editor = home.drafts
    editor.pick_all.invoke()

    def locked(*_):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("kaizenlog.work_forms.remember", locked)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: True)
    editor.note_button.invoke()
    settle(home)
    settle(home)
    assert "日誌に反映しました" in editor.info["text"] and "選び直して" in editor.info["text"]
    (note,) = (tmp_path / "01 Daily Notes").glob("*.md")
    assert "途中　提案。" in note.read_text(encoding="utf-8")
    editor.close()


def test_pick_in_the_editor_reflect_and_reopen(desktop, tmp_path, monkeypatch):
    home = desktop[0].workspace
    board = Board(Config(vault_dir=tmp_path))
    board.complete(board.resume(board.create("経費精算")))
    board.create("会員番号00127の照合")
    home.start(board.cfg)
    settle(home)
    home.draft_buttons["daily"].invoke()
    settle(home)
    editor = home.drafts
    assert editor.value() == "確認結果はありません。"
    states = {line.masked: str(editor.work_boxes[line.key]["state"]) for line in editor.drafts.work[editor.day]}
    assert states == {True: "disabled", False: "normal"}
    editor.pick_all.invoke()
    assert editor.value() == "完了　経費精算。" and str(editor.pick_all["state"]) == "disabled"
    editor.text.insert("end", "\n本人の追記")
    box = next(b for b in editor.work_boxes.values() if str(b["state"]) == "normal")
    box.invoke()
    assert "経費精算" not in editor.value() and "本人の追記" in editor.value()
    box.invoke()
    assert editor.value() == "完了　経費精算。\n本人の追記"
    editor.tabs["request"].invoke()
    assert not editor.work.winfo_manager()
    editor.tabs["daily"].invoke()
    assert editor.value() == "完了　経費精算。\n本人の追記"
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **k: True)
    editor.note_button.invoke()
    settle(home)
    settle(home)
    assert "日誌に反映しました" in editor.info["text"]
    editor.close()
    home.draft_buttons["daily"].invoke()
    settle(home)
    assert home.drafts.value() == "完了　経費精算。"
    home.drafts.close()


@pytest.mark.parametrize("count", [1, 2, 4, 5, 30])
def test_the_list_of_work_settles_at_any_length(desktop, tmp_path, count):
    home = desktop[0].workspace
    board = Board(Config(vault_dir=tmp_path))
    for i in range(count):
        board.create(f"作業 {i}")
    home.start(board.cfg)
    settle(home)
    home.draft_buttons["daily"].invoke()
    settle(home)
    editor = home.drafts
    home.root.deiconify()
    home.root.update()
    assert len(editor.work_boxes) == count
    assert editor.text.winfo_height() > 100
    editor.pick_all.invoke()
    assert len(editor.value().splitlines()) == count
    editor.win.destroy()


def test_sharing_offers_the_item_name_and_withdraws_it_when_turned_off(desktop, tmp_path):
    home = desktop[0].workspace
    board = Board(Config(vault_dir=tmp_path))
    task = board.create("見積書の合計をチェック")
    home.start(board.cfg)
    settle(home)
    home.memo_check_button.invoke()
    editor = home.editor
    editor.radios["confirmed"].invoke()
    assert not editor.result.get()
    editor.share_box.invoke()
    assert editor.result.get() == "「見積書の合計をチェック」を確認"
    editor.share_box.invoke()
    assert not editor.result.get()
    editor.share_box.invoke()
    editor.radios["investigate"].invoke()
    assert not editor.share.get() and not editor.result.get()
    editor.radios["confirmed"].invoke()
    assert not editor.result.get()
    editor.share_box.invoke()
    editor.save_button.invoke()
    settle(home)
    assert make_drafts(board, board.tasks()[0]).daily == "「見積書の合計をチェック」を確認。"
    assert board.tasks()[0].id == task.id
