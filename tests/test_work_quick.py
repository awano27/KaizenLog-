"""Second launch, shortcut, notices and waiting after the window is closed."""

import ctypes
import os
import sqlite3
import subprocess
import sys
import threading
from ctypes import wintypes as wt
from datetime import timedelta
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import pytest

from kaizenlog import work_desktop, work_quick, work_return
from kaizenlog.config import Config
from kaizenlog.work_desktop import Choice, Desktop, instance_key, load_choice, save_choice
from kaizenlog.work_quick import DesktopLink
from kaizenlog.workspace import Board
from tests import test_workspace_home

desktop = test_workspace_home.desktop
settle = test_workspace_home.settle
windows = pytest.mark.skipif(os.name != "nt", reason="uses real Windows messages")


class FakeDesktop:
    def __init__(self):
        self.queue, self.applied, self.notices, self.taken = [], [], [], set()
        self.front = False
        self.forgotten = 0

    def in_front(self):
        return self.front

    def forget_notice(self):
        self.forgotten += 1

    def events(self):
        found, self.queue = self.queue, []
        return found

    def apply(self, choice):
        self.applied.append(choice)
        return choice.shortcut not in self.taken

    @property
    def waiting(self):
        return self.applied[-1].resident

    def notify(self, title, text):
        self.notices.append((title, text))
        return True


@pytest.fixture
def linked(desktop, tmp_path):
    view = desktop[0]
    home = view.workspace
    home.link = DesktopLink(home, FakeDesktop())
    home.start(Config(vault_dir=tmp_path))
    settle(home)
    return view, home, home.link


def _event(link, name, window=0):
    link.desktop.queue.append((name, window))
    link.root.after_cancel(link._timer)
    link._poll()


def _tick(link):
    link.root.after_cancel(link._timer)
    link._poll()


def _job(home, title):
    home.memo.insert(0, title)
    home.save_button.invoke()
    settle(home)
    return next(task for task in home.tasks if task.title == title)


def _due_job(home, title):
    """A job whose return time has come. The home's own watch has not looked yet."""
    job = _job(home, title)
    work_return.choose(home.board, job, home.board.now() + timedelta(minutes=5))
    home._reload()
    settle(home)
    real = home.board.now
    home.board.now = lambda: real() + timedelta(minutes=6)
    return job


def _search(home, text):
    home.find_entry.delete(0, "end")
    home.find_entry.insert(0, text)
    home.find_button.invoke()
    settle(home)


def _until(home, condition):
    limit = monotonic() + 8
    while not condition():
        assert monotonic() < limit
        home.root.update()
        sleep(0.01)


def _save_note(home, link, text, preset=0):
    link.quick.memo.insert(0, text)
    link.quick.back.current(preset)
    link.quick.save_button.invoke()
    _until(home, lambda: link.quick is None)
    settle(home)


def test_everything_starts_off_and_a_damaged_choice_is_ignored(tmp_path):
    board = Board(Config(vault_dir=tmp_path))
    assert load_choice(board) == Choice("", False) and not list(tmp_path.iterdir())
    save_choice(board, Choice("Ctrl + Alt + K", True))
    assert load_choice(board) == Choice("Ctrl + Alt + K", True)
    path = tmp_path / ".kaizenlog" / "home-desktop.json"
    for text in ("{", "[]", '{"shortcut": "Ctrl + C", "resident": 1}', '{"shortcut": [], "resident": true}'):
        path.write_text(text, encoding="utf-8")
        assert load_choice(board).shortcut == ""


def test_homes_for_different_settings_are_separate(tmp_path):
    assert instance_key(tmp_path / "a.toml") != instance_key(tmp_path / "b.toml")
    assert instance_key(tmp_path / "x" / ".." / "a.toml") == instance_key(tmp_path / "a.toml")


def test_note_is_saved_with_a_return_time_without_moving_the_selection(linked):
    _, home, link = linked
    home.memo.insert(0, "選択中")
    home.save_button.invoke()
    settle(home)
    home.memo.insert(0, "ホームの書きかけ")
    _event(link, "quick")
    _save_note(home, link, "割り込みの電話", preset=1)
    assert [t.title for t in home.tasks] == ["割り込みの電話", "選択中"]
    assert home.selected.title == "選択中" and home.memo.get() == "ホームの書きかけ"
    assert list(work_return.load(home.board)) == [home.tasks[0].id]


@pytest.mark.parametrize("behind", ["journal", "editor"])
def test_return_time_of_a_note_is_announced_while_the_list_is_covered(linked, behind):
    _, home, link = linked
    if behind == "journal":
        home.show_details()
    else:
        link.settings()
    _event(link, "quick")
    _save_note(home, link, "折り返しの電話", preset=1)
    real = home.board.now
    home.board.now = lambda: real() + timedelta(hours=2)
    home._watch_returns()
    home._watch_returns()
    assert [text for _, text in link.desktop.notices] == ["「折り返しの電話」"]


def test_shortcut_right_after_saving_opens_the_next_note(linked, monkeypatch):
    _, home, link = linked
    monkeypatch.setattr(work_quick, "_CONFIRM_MS", 60_000)
    _event(link, "quick")
    first = link.quick
    first.memo.insert(0, "一件目")
    first.save_button.invoke()
    _until(home, lambda: first.state == "saved")
    _event(link, "quick")
    assert link.quick is not first and not first.win.winfo_exists()
    assert link.quick.state == "typing" and link.quick.memo.get() == ""
    second = link.quick
    second.memo.insert(0, "二件目")
    second.save_button.invoke()
    _until(home, lambda: second.state == "saved")
    assert {task.title for task in home.board.tasks()} == {"一件目", "二件目"}


def test_note_keeps_text_after_closing_and_after_a_failure(linked, monkeypatch):
    _, home, link = linked
    _event(link, "quick")
    first = link.quick
    first.memo.insert(0, "途中の文")
    _event(link, "quick")
    assert link.quick is first
    first.close_button.invoke()
    _event(link, "quick")
    assert link.quick.memo.get() == "途中の文"
    real = home.board.create
    monkeypatch.setattr(home.board, "create", lambda *_, **__: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
    link.quick.save_button.invoke()
    _until(home, lambda: "保存できませんでした" in link.quick.info["text"])
    assert link.quick.memo.get() == "途中の文" and str(link.quick.memo["state"]) == "normal"
    monkeypatch.setattr(home.board, "create", real)
    link.quick.save_button.invoke()
    _until(home, lambda: link.quick is None)
    assert len(home.board.tasks()) == 1 and not link.typed


def test_note_that_lost_only_its_return_time_is_not_saved_twice(linked, monkeypatch):
    _, home, link = linked
    monkeypatch.setattr(work_return, "choose", lambda *_: (_ for _ in ()).throw(ValueError("止まった")))
    _event(link, "quick")
    note = link.quick
    note.memo.insert(0, "折り返しの電話")
    note.back.current(2)
    note.save_button.invoke()
    _until(home, lambda: "付けられませんでした" in note.info["text"])
    assert "保存しました" in note.info["text"] and "ホームで" in note.info["text"]
    assert note.win.winfo_exists() and str(note.memo["state"]) == str(note.save_button["state"]) == "disabled"
    assert note.win.focus_lastfor() is note.close_button
    # Tk drops a key that a test generates while another window holds the keyboard, so take it first.
    note.close_button.focus_force()
    note.win.event_generate("<Return>")
    _until(home, lambda: link.quick is None and len(home.tasks) == 1)
    _event(link, "quick")
    assert link.quick.memo.get() == "" and not work_return.load(home.board)
    assert [t.title for t in home.board.tasks()] == ["折り返しの電話"]


def test_note_over_an_open_editor_gives_the_keyboard_back(linked):
    _, home, link = linked
    home.memo.insert(0, "編集する作業")
    home.save_button.invoke()
    settle(home)
    home.edit_button.invoke()
    editor = home.root.grab_current()
    home.fields["title"].insert("end", "（追記）")
    _event(link, "quick")
    _save_note(home, link, "割り込み")
    assert home.root.grab_current() is editor and home.fields["title"].get() == "編集する作業（追記）"
    assert len(home.tasks) == 1
    editor.destroy()
    _until(home, lambda: len(home.tasks) == 2)


def test_window_comes_forward_while_a_drop_down_list_holds_the_keyboard(linked):
    _, home, link = linked
    _job(home, "編集する作業")
    home.edit_button.invoke()
    editor = home.root.grab_current()
    # As ttk does for the list of a drop-down: a window that Tk made by itself takes the grab,
    # and tkinter has no object for it.
    listing = f"{editor}.listing"
    home.root.tk.call("toplevel", listing)
    home.root.tk.call("wm", "withdraw", listing)
    home.root.tk.call("grab", "set", listing)
    home.root.withdraw()
    _event(link, "show")
    assert home.root.state() == "normal"


@windows
def test_note_keeps_the_keyboard_when_a_drop_down_list_was_open(linked):
    _, home, link = linked
    _job(home, "編集する作業")
    home.edit_button.invoke()
    editor = home.root.grab_current()
    call = home.root.tk.call
    # What ttk does when the list opens and closes, without a window that has to appear on the screen.
    listing = str(call("ttk::combobox::PopdownWindow", str(home.fields["project"])))
    call("event", "generate", listing, "<Map>")
    assert str(call("grab", "current", str(home.root))) == listing
    _event(link, "quick")
    note = link.quick
    assert note.editor is editor
    # The list loses the keyboard to the note. Left open, it would now take keyboard and mouse back.
    call("event", "generate", f"{listing}.f.l", "<FocusOut>")
    call("event", "generate", listing, "<Unmap>")
    assert home.root.grab_current() is note.win
    note.close_button.invoke()
    assert home.root.grab_current() is editor


def test_closing_the_home_waits_for_a_note_that_holds_text(linked, monkeypatch):
    view, home, link = linked
    _event(link, "quick")
    note = link.quick
    note.memo.insert(0, "書きかけ")
    view.on_close()
    assert not view.controller._closed and link.quick is note
    assert note.memo.get() == "書きかけ" and "入力は消えます" in note.info["text"]
    # A save that is still running may fail and hand the text back, so it is waited for as well.
    gate, create = threading.Event(), home.board.create
    monkeypatch.setattr(home.board, "create", lambda *args, **kw: gate.wait(8) and create(*args, **kw))
    note.save_button.invoke()
    view.on_close()
    assert note.state == "saving" and not view.controller._closed and link.quick is note
    assert "保存しています" in note.info["text"]
    gate.set()
    _until(home, lambda: link.quick is None)
    assert [task.title for task in home.board.tasks()] == ["書きかけ"]
    _event(link, "quick")
    view.on_close()
    assert view.controller._closed and link.quick is None


def test_window_closes_for_good_unless_waiting_was_chosen(linked):
    view, home, link = linked
    assert not link.hide()
    home.root.deiconify()
    home.memo.focus_set()
    home.root.update()
    assert home.root.focus_lastfor() is home.memo
    home.desktop_button.invoke()
    link.editor.resident_box.invoke()
    link.editor.save_button.invoke()
    assert load_choice(home.board) == Choice("", True)
    home.memo.insert(0, "閉じる前の文")
    view.on_close()
    assert home.root.state() == "withdrawn" and "終了" in link.desktop.notices[0][1]
    _event(link, "show")
    assert home.root.state() == "normal" and home.memo.get() == "閉じる前の文"
    home.root.update()
    assert home.root.focus_lastfor() is home.memo
    _event(link, "quit")
    assert view.controller._closed


def test_notice_about_waiting_only_shows_the_window(linked):
    view, home, link = linked
    save_choice(home.board, Choice("", True))
    for title in ("経費精算", "見積の照合"):
        home.memo.insert(0, title)
        home.save_button.invoke()
        settle(home)
    home.start(home.board.cfg)
    settle(home)
    home.find_entry.insert(0, "経費")
    home.find_button.invoke()
    settle(home)
    chosen = home.selected.id
    view.on_close()
    assert home.root.state() == "withdrawn" and len(link.desktop.notices) == 1
    _event(link, "notice")
    settle(home)
    assert home.root.state() == "normal"
    assert home.find_entry.get() == "経費" and home.selected.id == chosen


def test_quit_treats_an_open_note_as_closing_the_window_does(linked):
    view, home, link = linked
    _event(link, "quick")
    note = link.quick
    note.memo.insert(0, "書きかけ")
    _event(link, "quit")
    assert not view.controller._closed and link.quick is note
    assert "入力は消えます" in note.info["text"] and not home.status["text"].startswith("開いている画面")
    note.memo.delete(0, "end")
    _event(link, "quit")
    assert view.controller._closed and link.quick is None


def test_quit_waits_for_an_open_editor_or_question(linked):
    view, home, link = linked
    home._prompting = True
    _event(link, "quit")
    assert not view.controller._closed and home.status["text"].startswith("開いている画面を閉じて")
    home._prompting = False
    home.feedback("")
    home.desktop_button.invoke()
    _event(link, "quit")
    assert not view.controller._closed and home.status["text"].startswith("開いている画面を閉じて")


def test_taken_shortcut_keeps_the_working_choice(linked):
    _, home, link = linked
    link.desktop.taken = {"Ctrl + Alt + K"}
    home.desktop_button.invoke()
    link.editor.shortcut_box.invoke()
    link.editor.save_button.invoke()
    assert link.editor.win.winfo_exists() and "使っています" in link.editor.info["text"]
    assert link.desktop.applied[-1] == Choice() == load_choice(home.board)
    link.editor.keys.set("Ctrl + Alt + Space")
    link.editor.save_button.invoke()
    assert load_choice(home.board).shortcut == "Ctrl + Alt + Space"
    link.desktop.taken.add("Ctrl + Alt + Space")
    home.start(home.board.cfg)
    settle(home)
    assert "Ctrl + Alt + Space" in home.status["text"]


def test_sample_never_takes_the_shortcut_or_waits(linked):
    view, home, link = linked
    save_choice(home.board, Choice("Ctrl + Alt + K", True))
    home.board = None
    home.try_sample()
    settle(home)
    settle(home)
    assert link.desktop.applied[-1] == Choice() and not link.hide()
    _event(link, "quick")
    assert link.quick is None


def test_notice_opens_the_due_job(linked):
    _, home, link = linked
    for title in ("先に戻る", "あと"):
        home.memo.insert(0, title)
        home.save_button.invoke()
        settle(home)
    first = home.tasks[1]
    work_return.choose(home.board, first, home.board.now() + timedelta(minutes=5))
    home._reload()
    settle(home)
    real = home.board.now
    home.board.now = lambda: real() + timedelta(minutes=6)
    home._watch_returns()
    assert link.desktop.notices == [("戻る時刻です", "「先に戻る」")]
    home.root.withdraw()
    _event(link, "notice")
    _until(home, lambda: home.selected.id == first.id)
    assert home.root.state() == "normal"


def test_no_notice_while_the_app_is_in_front(linked):
    _, home, link = linked
    home.memo.insert(0, "見ている間に時刻が来る")
    home.save_button.invoke()
    settle(home)
    work_return.choose(home.board, home.tasks[0], home.board.now() + timedelta(minutes=5))
    home._reload()
    settle(home)
    real = home.board.now
    home.board.now = lambda: real() + timedelta(minutes=6)
    link.desktop.front = True
    home._watch_returns()
    assert not link.desktop.notices and home.status["text"].startswith("戻る時刻です。")


def test_notice_comes_while_only_the_note_or_the_journal_is_in_front(linked):
    _, home, link = linked
    other = _job(home, "別の作業")
    job = _due_job(home, "戻る作業")
    home.refresh(other.id)
    settle(home)
    link.desktop.front = True
    _event(link, "quick")
    home._watch_returns()
    # The home can be minimized behind the note, and nobody reads its status line there.
    assert len(link.desktop.notices) == 1 and not link.desktop.forgotten
    _event(link, "notice")
    # However long the note takes: its job is opened once the note is closed.
    link._open_until = 0
    _tick(link)
    assert link.quick and home.selected.id == other.id
    _save_note(home, link, "割り込みの電話")
    _until(home, lambda: home.selected.id == job.id and link.desktop.forgotten)
    home.refresh(other.id)
    settle(home)
    home.show_details()
    link.announce([job])
    assert len(link.desktop.notices) == 2
    _event(link, "notice")
    _until(home, lambda: not home._details_visible and home.selected.id == job.id)


def test_pressed_notice_keeps_a_search_that_shows_its_job(linked):
    _, home, link = linked
    other = _job(home, "見積の照合")
    job = _due_job(home, "請求の照合")
    home._watch_returns()
    _search(home, "照合")
    home.refresh(other.id)
    settle(home)
    _event(link, "notice")
    _until(home, lambda: home.selected.id == job.id)
    assert home.find_entry.get() == "照合" and len(home._group) == 2
    _search(home, "見積")
    assert home.selected.id == other.id
    link.announce([job])
    _event(link, "notice")
    _until(home, lambda: home.selected.id == job.id)
    assert home.find_entry.get() == ""


def test_pressed_notice_waits_for_a_busy_home_but_not_for_long(linked, monkeypatch):
    _, home, link = linked
    other = _job(home, "見積の照合")
    job = _due_job(home, "請求の照合")
    home._watch_returns()
    home.refresh(other.id)
    settle(home)
    home.busy = True
    _event(link, "notice")
    assert home.selected.id == other.id
    home.busy = False
    _tick(link)
    _until(home, lambda: home.selected.id == job.id)
    home.refresh(other.id)
    settle(home)
    monkeypatch.setattr(work_quick, "_OPEN_WAIT", -1)
    link.announce([job])
    home.busy = True
    _event(link, "notice")
    home.busy = False
    _tick(link)
    settle(home)
    assert home.selected.id == other.id


def test_pressed_notice_leaves_the_home_alone_once_its_job_is_no_longer_due(linked):
    _, home, link = linked
    other = _job(home, "見積の照合")
    job = _due_job(home, "請求の照合")
    home._watch_returns()
    work_return.choose(home.board, job, None)
    home._reload()
    settle(home)
    _search(home, "見積")
    _event(link, "notice")
    settle(home)
    assert home.find_entry.get() == "見積" and home.selected.id == other.id


def test_pressed_notice_changes_nothing_under_an_open_editor_or_message(linked, monkeypatch):
    _, home, link = linked
    other = _job(home, "見積の照合")
    job = _due_job(home, "請求の照合")
    home._watch_returns()
    home.refresh(other.id)
    settle(home)
    home.edit_button.invoke()
    editor = home.root.grab_current()
    _event(link, "notice")
    _tick(link)
    settle(home)
    assert home.selected.id == other.id and home.root.grab_current() is editor and not link._opening
    editor.destroy()
    # A question of the home: answering it within the wait does not make the notice act after all.
    home._prompting = True
    link.announce([job])
    _event(link, "notice")
    home._prompting = False
    _tick(link)
    settle(home)
    assert home.selected.id == other.id and not link._opening
    # A message or a file chooser of Windows, as the journal opens them too.
    monkeypatch.setattr(work_quick, "blocked", lambda _: True)
    home.show_details()
    link.announce([job])
    _event(link, "notice")
    _tick(link)
    settle(home)
    assert home._details_visible and home.selected.id == other.id and not link._opening


_LAUNCH = "import sys; sys.path.insert(0, sys.argv[2]); from kaizenlog.work_desktop import enter; print(enter(sys.argv[1], wait=1))"

_SOURCE = str(Path(work_desktop.__file__).parents[1])


def _launch(key):
    done = subprocess.run([sys.executable, "-c", _LAUNCH, key, _SOURCE], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@windows
def test_second_launch_shows_the_first_and_replaces_it_only_when_stuck():
    key = uuid4().hex
    lock = work_desktop.enter(key)
    helper = Desktop(key)
    try:
        assert lock and helper.start()
        assert _launch(key) == "None" and helper.events() == [("show", 0)]
        helper._alive_until = 0
        assert _launch(key) == "0" and not helper.events()
    finally:
        helper.close()
        work_desktop.leave(lock)
    assert _launch(key) not in ("None", "0")


def _icon_is_there(helper):
    class Identifier(ctypes.Structure):
        _fields_ = [("size", wt.DWORD), ("hwnd", wt.HWND), ("id", wt.UINT), ("guid", ctypes.c_byte * 16)]

    found = ctypes.windll.shell32.Shell_NotifyIconGetRect
    found.argtypes = (ctypes.POINTER(Identifier), ctypes.POINTER(wt.RECT))
    identifier = Identifier(ctypes.sizeof(Identifier), helper._hwnd, 1)
    return found(ctypes.byref(identifier), ctypes.byref(wt.RECT())) == 0


@windows
def test_icon_that_only_carried_a_notice_goes_once_the_user_is_back():
    helper = Desktop(uuid4().hex)
    assert helper.start()
    try:
        # The icon as a notice leaves it. No notice itself, which would pop up on the developer's screen.
        if not helper._call(helper._show_icon):
            pytest.skip("this session has no notification area")
        helper.events()
        assert _icon_is_there(helper) and not helper.waiting
        helper.forget_notice()
        limit = monotonic() + 3
        while _icon_is_there(helper) and monotonic() < limit:
            sleep(0.01)
        assert not _icon_is_there(helper)
        helper.apply(Choice("", True))
        helper.forget_notice()
        sleep(0.3)
        assert _icon_is_there(helper)
    finally:
        helper.close()


@windows
def test_icon_returns_after_the_taskbar_restarts():
    helper = Desktop(uuid4().hex)
    assert helper.start()
    try:
        helper.apply(Choice("", True))
        if not helper.waiting:
            pytest.skip("this session has no notification area")
        # As after a first try that failed: the user chose to wait, but no icon is there.
        helper._call(helper._hide_icon)
        assert not helper.waiting
        work_desktop._send(helper._hwnd, helper._restarted, 0, 0, 2, 3000, None)
        assert helper.waiting
    finally:
        helper.close()


@windows
def test_shortcut_is_reported_as_taken_and_given_back(monkeypatch):
    # Ctrl + Alt + Shift + F24: not a key that the developer's own apps are likely to use meanwhile.
    monkeypatch.setitem(work_desktop.SHORTCUTS, "試験用", (0x7, 0x87))
    first, second = Desktop(uuid4().hex), Desktop(uuid4().hex)
    choice = Choice("試験用")
    assert first.start() and second.start()
    try:
        if not first.apply(choice):
            pytest.skip("another app uses this shortcut")
        assert not second.apply(choice)
        work_desktop._post(first._hwnd, 0x0312, 1, 0)
        limit = monotonic() + 3
        while not (events := first.events()) and monotonic() < limit:
            sleep(0.01)
        assert events[0][0] == "quick"
        first.apply(Choice())
        assert second.apply(choice)
    finally:
        first.close()
        second.close()
    assert first.apply(choice) is False and not first.notify("閉じた後", "")
