"""Exercise the primary launcher and real Tk controls against fictional data only."""

import gc
import sys
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import monotonic, sleep

import pytest

from kaizenlog import cli, home_gui, home_service, journal_service, work_files
from kaizenlog.config import Config, default_config_path
from kaizenlog.home_gui import HomeController, HomeView, ResultQueue
from kaizenlog.workspace import Board


def settle(home):
    limit = monotonic() + 10
    while monotonic() < limit:
        home.root.update()
        if not home.busy:
            return
        sleep(0.01)
    pytest.fail("work home did not settle")


@pytest.fixture(scope="module")
def tk_host():
    # One Tcl interpreter, but a fresh application window for every test.
    try:
        host = tk.Tk()
    except tk.TclError as exc:
        if "display" not in str(exc).lower():
            raise
        pytest.skip(f"Tk display unavailable: {exc}")
    host.withdraw()
    yield host
    host.destroy()
    # Collect cycles containing Tk variables on their owning thread before the next
    # module starts workers (which can otherwise trigger Python's cyclic collector).
    gc.collect()


@pytest.fixture
def desktop(tmp_path, monkeypatch, tk_host):
    monkeypatch.chdir(tmp_path)
    for name in ("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.delenv("KAIZENLOG_CONFIG", raising=False)
    root = tk.Toplevel(tk_host)

    def unexpected_dialog(*args, **kwargs):
        pytest.fail("Unexpected interactive prompt in automated GUI test")

    for target in (
        "filedialog.askopenfilename",
        "filedialog.askdirectory",
        "messagebox.askyesno",
        "messagebox.showinfo",
        "messagebox.showerror",
    ):
        monkeypatch.setattr("tkinter." + target, unexpected_dialog)
    root.withdraw()
    failures = []
    monkeypatch.setattr(tk_host, "report_callback_exception", lambda *info: failures.append(info[1]))
    with ThreadPoolExecutor(max_workers=2) as pool:
        view = HomeView(root)
        saves = []
        controller = HomeController(
            None,
            service=None,
            journal=journal_service,
            view=view,
            root=root,
            scheduler=root,
            executor=pool,
            queue=ResultQueue(),
            on_setup_saved=saves.append,
        )
        view.bind_controller(controller)
        try:
            yield view, saves
        finally:
            controller.close()
        assert not failures, failures


def test_configless_welcome_is_read_only_and_demo_isolated(desktop):
    view, saves = desktop
    view.show_setup_entry()
    home = view.workspace
    assert not default_config_path().exists()
    home.try_sample_button.invoke()
    settle(home)
    assert home.sample is not None
    task = home.selected
    assert task.project == "受注管理" and Path(task.target).name == "orders.csv"
    assert "00127" in Path(task.target).read_text(encoding="utf-8-sig")
    assert home.board.path.is_relative_to(Path(home.sample.name))
    home.exit_button.invoke()
    settle(home)
    assert home.sample is None and home.board is None
    assert not saves and not default_config_path().exists()
    home.begin_button.invoke()
    home.setup_save_button.invoke()
    settle(home)
    assert len(saves) == 1
    assert saves[0].config_path == default_config_path()
    assert default_config_path().is_file()
    assert not Board(home_gui.load_config(str(default_config_path()))).tasks()


def test_existing_config_open_save_resume_and_edit(desktop, tmp_path, monkeypatch):
    view, saves = desktop
    cfg = Config(vault_dir=tmp_path / "work")
    view.controller.cfg = cfg
    view.controller.service = home_service
    view.set_setup_available(False)
    home = view.workspace
    settle(home)
    assert not cfg.vault_dir.exists()
    home.memo.insert(0, "会議前のメモ")
    home.save_button.invoke()
    home.save_button.invoke()
    settle(home)
    (first,) = home.board.tasks()
    assert first.title == "会議前のメモ"
    assert not home.memo.get()
    home.edit_button.invoke()
    home.fields["project"].insert(0, "調査")
    home.fields["next_step"].insert(0, "異なる条件で比較する")
    home.dialog_save.invoke()
    settle(home)
    assert home.selected.project == "調査"
    home.check_entry.insert(0, "比較対象は同一か")
    home.add_button.invoke()
    settle(home)
    assert len(home.selected.checks) == 1
    home.resume_button.invoke()
    settle(home)
    assert home.selected.status == "active"
    home.resume_button.invoke()
    settle(home)
    assert home.selected.status == "paused"
    doc = tmp_path / "含 空白.csv"
    doc.write_text("code\n00127", encoding="utf-8")
    home.drop(doc)
    settle(home)
    assert len(home.board.tasks()) == 2
    assert home.selected.title == doc.name
    opened = []
    monkeypatch.setattr(work_files, "open_local", lambda path, stamp: opened.append((path, stamp)))
    home.open_button.invoke()
    settle(home)
    assert opened == [(doc, home.selected.stamp)]
    assert home.selected.status == "paused"
    doc.write_text("code\nupdated", encoding="utf-8")
    home.refresh_button.invoke()
    settle(home)
    assert "変更" in home.file_message.cget("text")
    home.version_button.invoke()
    settle(home)
    assert Board(cfg).inspect(home.selected) == "current"
    moved = doc.rename(tmp_path / "移動.csv")
    home.refresh_button.invoke()
    settle(home)
    assert "見つかりません" in home.file_message.cget("text")
    monkeypatch.setattr("tkinter.filedialog.askopenfilename", lambda **kwargs: str(moved))
    home.attach_button.invoke()
    settle(home)
    assert home.selected.target == str(moved)
    assert not saves
    home.detail_button.invoke()
    assert view._details.winfo_manager() == "grid"
    view.home_button.invoke()
    settle(home)
    assert not view._details.winfo_manager()


def test_sample_switch_reaches_launcher_without_config(monkeypatch):
    seen = []
    monkeypatch.setattr(home_gui, "main", lambda args: seen.extend(args) or 0)
    assert cli.main(["home", "--sample"]) == 0
    assert seen == ["--sample"]


def test_delayed_real_setup_never_relabels_real_data_as_a_sample(desktop, tmp_path):
    view, _ = desktop
    home = view.workspace
    view.show_setup_entry()
    home.show_details()
    view.set_buttons_enabled(False)
    view.home_button.invoke()
    assert home._details_visible
    view.set_buttons_enabled(True)
    view.home_button.invoke()
    home.try_sample_button.invoke()
    real = Config(vault_dir=tmp_path / "private")
    home.start(real)
    settle(home)
    assert home.sample and home.board.cfg.vault_dir == Path(home.sample.name)
    home.memo.insert(0, "サンプルだけ")
    home.save_button.invoke()
    settle(home)
    assert not real.vault_dir.exists()
    home.end_sample()
    settle(home)
    assert not home.sample and home.board.cfg == real
    assert not home.tasks


def test_inflight_refresh_and_add_cannot_clear_unsubmitted_text(desktop, tmp_path):
    view, _ = desktop
    home = view.workspace
    cfg = Config(vault_dir=tmp_path)
    Board(cfg).create("テスト")
    home.start(cfg)
    settle(home)
    home.refresh()
    home.check_entry.insert(0, "読み込み中に入力")
    settle(home)
    assert home.check_entry.get() == "読み込み中に入力"
    home.add_button.invoke()
    home.check_entry.delete(0, "end")
    home.check_entry.insert(0, "次の項目")
    settle(home)
    assert home.selected.checks[0].label == "読み込み中に入力"
    assert home.check_entry.get() == "次の項目"
    home.refresh()
    home.memo.insert(0, "急ぎの割り込み")
    home.save_button.invoke()
    home.save_button.invoke()
    settle(home)
    assert [t.title for t in home.board.tasks()] == ["急ぎの割り込み", "テスト"]


def test_closing_sample_cleans_up_only_after_the_writer_finishes(desktop):
    view, _ = desktop
    home = view.workspace
    view.show_setup_entry()
    home.try_sample_button.invoke()
    settle(home)
    temporary = Path(home.sample.name)
    started, resume, finished = Event(), Event(), Event()
    board = home.board

    def save():
        started.set()
        assert resume.wait(timeout=10)
        return board.create("終了中の記録")

    home._run(save, lambda _: pytest.fail("Called a Tk handler after close"))
    worker = home._worker
    try:
        assert started.wait(timeout=5)
        view.controller.close()
        assert temporary.is_dir()
        worker.add_done_callback(lambda _: finished.set())
    finally:
        resume.set()
    assert worker.result(timeout=5).title == "終了中の記録"
    assert finished.wait(timeout=5) and not temporary.exists()


def test_long_list_paging_and_search_keep_the_right_task_and_all_daily_counts(desktop, tmp_path):
    view, _ = desktop
    home = view.workspace
    cfg = Config(vault_dir=tmp_path)
    board = Board(cfg)
    path = tmp_path / "costs.csv"
    path.write_bytes(b"sample")
    older = board.create("請求の確認", path=path, project="会計")
    older = board.add_check(older, "端数処理")
    recent = board.add_check(board.create("今朝の仕事"), "照合")
    board.review(recent, recent.checks[0].id, "confirmed")
    for i in range(14):
        board.create(f"新規 {i}")
    home.start(cfg)
    settle(home)
    assert len(home.tasks) == 16 and len(home.list.body.winfo_children()) < 16
    home.older_button.invoke()
    settle(home)
    assert home.selected.title != "新規 13"
    home.newer_button.invoke()
    settle(home)
    assert home.selected.title == "新規 13"
    for query in ("会計", "costs.CSV", "端数処理", "請求"):
        home.find_entry.delete(0, "end")
        home.find_entry.insert(0, query)
        home.find_button.invoke()
        settle(home)
        assert home.selected == older
        assert home.view.state(older) == "current"
        assert "確認済み 1" in home.summary["text"]
    home.find_entry.insert("end", "該当なし")
    home.find_button.invoke()
    settle(home)
    assert home.selected is None
    home.memo.insert(0, "検索中も保存できる")
    home.save_button.invoke()
    settle(home)
    assert home.selected.title == "検索中も保存できる" and not home.find_entry.get()
    assert len(home.tasks) == 17


def test_change_folder_to_document_and_back(desktop, tmp_path, monkeypatch):
    view, _ = desktop
    home = view.workspace
    cfg = Config(vault_dir=tmp_path)
    Board(cfg).create(path=tmp_path)
    home.start(cfg)
    settle(home)
    path = tmp_path / "明細.csv"
    path.write_bytes(b"id\n00127")
    monkeypatch.setattr("tkinter.filedialog.askopenfilename", lambda **kw: str(path))
    home.attach_button.invoke()
    settle(home)
    assert home.selected.target == str(path)
    monkeypatch.setattr("tkinter.filedialog.askdirectory", lambda **kw: str(tmp_path))
    home.folder_button.invoke()
    settle(home)
    assert home.selected.target == str(tmp_path)


def test_record_only_observed_facts_then_confirm_without_retyping(desktop, tmp_path):
    view, _ = desktop
    home = view.workspace
    cfg = Config(vault_dir=tmp_path)
    board = Board(cfg)
    task = board.add_check(board.create("印刷"), "文字の重なりを調べる")
    key = task.checks[0].id
    home.start(cfg)
    settle(home)
    home.check_buttons[key].invoke()
    editor = home.editor
    assert str(editor.result["state"]) == "disabled"
    editor.observed.insert(0, "テストを実行した")
    editor.save_button.invoke()
    settle(home)
    assert home.selected.checks[0].state == "pending"
    assert home.selected.checks[0].observed == "テストを実行した"
    home.check_buttons[key].invoke()
    home.editor.radios["confirmed"].invoke()
    assert home.editor.observed.get() == "テストを実行した"
    home.editor.result.insert(0, "重なりなし")
    home.editor.save_button.invoke()
    settle(home)
    assert home.selected.checks[0].result == "重なりなし"
    assert home.selected.checks[0].observed == "テストを実行した"


def test_csv_workflow_through_real_buttons_and_edited_drafts(desktop, monkeypatch):
    view, saves = desktop
    home = view.workspace
    view.show_setup_entry()
    home.try_sample_button.invoke()
    settle(home)
    assert [c.state for c in home.selected.checks] == ["confirmed", "pending"]
    assert home.summary["text"].find("確認済み 1") >= 0
    home.resume_button.invoke()
    settle(home)
    assert home.selected.status == "active"
    key = home.selected.checks[1].id
    home.check_buttons[key].invoke()
    editor = home.editor
    editor.example_button.invoke()
    assert editor.state.get() == "investigate"
    editor.save_button.invoke()
    settle(home)
    assert [c.state for c in home.selected.checks] == ["confirmed", "investigate"]
    assert "要調査 1" in home.summary["text"]
    home.draft_buttons["daily"].invoke()
    settle(home)
    preview = home.drafts
    assert "文字化けは解消" in preview.value()
    assert preview._leave_text(forward=True) == "break"
    assert preview._leave_text(forward=False) == "break"
    assert "\t" not in preview.value()
    assert "00127" not in preview.value()
    preview.text.insert("end", "\n補足を追記")
    preview.tabs["request"].invoke()
    assert "00127" in preview.value() and "127" in preview.value()
    assert "切り分け" in preview.value()
    preview.tabs["handoff"].invoke()
    assert "まずCSVをテキストで開き" in preview.value()
    preview.tabs["history"].invoke()
    assert "受注管理" in preview.value()
    preview.tabs["daily"].invoke()
    assert "補足を追記" in preview.value()
    copied = []
    monkeypatch.setattr(preview.win, "clipboard_clear", lambda: copied.clear())
    monkeypatch.setattr(preview.win, "clipboard_append", copied.append)
    preview.copy_button.invoke()
    settle(home)
    assert copied == [preview.value()]
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **kw: False)
    preview.note_button.invoke()
    settle(home)
    assert not home.board.cfg.daily_notes_path.exists()
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **kw: True)
    preview.note_button.invoke()
    settle(home)
    (note,) = home.board.cfg.daily_notes_path.glob("*.md")
    assert "補足を追記" in note.read_text(encoding="utf-8")
    assert "00127" not in note.read_text(encoding="utf-8")
    preview.win.destroy()
    home.check_buttons[key].invoke()
    home.editor.radios["confirmed"].invoke()
    home.editor.result.insert(0, "表示を再確認")
    home.editor.save_button.invoke()
    settle(home)
    assert home.selected.checks[1].state == "confirmed"
    assert not home.selected.checks[1].request
    assert "消える" not in home.selected.checks[1].result
    home.check_buttons[key].invoke()
    home.editor.radios["pending"].invoke()
    home.editor.save_button.invoke()
    settle(home)
    assert home.selected.checks[1].state == "pending"
    assert not home.selected.checks[1].observed
    assert not default_config_path().exists()
    assert not saves


@pytest.mark.skipif(sys.platform != "win32", reason="Windows drag-and-drop integration")
def test_native_drop_in_tk_creates_one_task(desktop, tmp_path):
    import ctypes
    import struct
    from ctypes import wintypes as wt

    view, _ = desktop
    view.controller.cfg = Config(vault_dir=tmp_path)
    view.set_setup_available(False)
    home = view.workspace
    settle(home)
    assert home._detach is not None
    path = tmp_path / "架空の 受注.csv"
    path.write_text("id\n00127", encoding="utf-8")
    user, kernel = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    user.GetAncestor.argtypes = (wt.HWND, wt.UINT)
    user.GetAncestor.restype = wt.HWND
    user.SendMessageW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    user.SendMessageW.restype = ctypes.c_ssize_t
    kernel.GlobalAlloc.argtypes = (wt.UINT, ctypes.c_size_t)
    kernel.GlobalAlloc.restype = wt.HGLOBAL
    kernel.GlobalLock.argtypes = (wt.HGLOBAL,)
    kernel.GlobalLock.restype = ctypes.c_void_p
    kernel.GlobalUnlock.argtypes = (wt.HGLOBAL,)
    kernel.GlobalUnlock.restype = wt.BOOL
    hwnd = user.GetAncestor(home.root.winfo_id(), 2)
    assert hwnd in work_files._hooks
    # DROPFILES, followed by the path and two wide nulls. DragFinish frees it.
    block = struct.pack("<IiiII", 20, 0, 0, 0, 1) + (str(path) + "\0\0").encode("utf-16-le")
    handle = kernel.GlobalAlloc(0x42, len(block))
    assert handle
    pointer = kernel.GlobalLock(handle)
    assert pointer
    ctypes.memmove(pointer, block, len(block))
    kernel.GlobalUnlock(handle)
    user.SendMessageW(hwnd, 0x233, handle, 0)
    settle(home)
    assert home.board.tasks() == (home.selected,)
    assert home.selected.target == str(path)
    home.show_details()
    assert hwnd not in work_files._hooks
