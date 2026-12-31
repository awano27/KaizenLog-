"""Synthetic document references only. Never launch an associated application."""

import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes as wt
from pathlib import Path
from types import SimpleNamespace

import pytest

from kaizenlog import work_files as files


@pytest.fixture
def launches(monkeypatch):
    opened = []
    monkeypatch.setattr(os, "startfile", lambda path, *args: opened.append(path), raising=False)
    return opened


@pytest.mark.parametrize("name", ["会員 一覧.CSV", "メモ.txt", "仕様.md", "資料.pdf", "集計.xlsx"])
def test_document_is_opened_only_on_request(tmp_path, launches, name):
    path = tmp_path / name
    path.write_bytes(b"fictional content")
    stamp = files.fingerprint(path)
    assert str(path) not in stamp and "fictional" not in stamp
    assert files.inspect_file(path, stamp) == "current"
    assert launches == []
    files.open_local(path, stamp)
    assert launches == [str(path)]


def test_change_with_unchanged_time_and_size_and_disappearance(tmp_path, launches):
    path = tmp_path / "orders.csv"
    path.write_bytes(b"00127")
    stamp = files.fingerprint(path)
    saved = path.stat()
    path.write_bytes(b"99999")
    os.utime(path, ns=(saved.st_atime_ns, saved.st_mtime_ns))
    assert files.inspect_file(path, stamp) == "changed"
    with pytest.raises(ValueError, match="変更"):
        files.open_local(path, stamp)
    moved = path.rename(tmp_path / "moved.csv")
    assert files.inspect_file(path, stamp) == "missing"
    with pytest.raises(ValueError):
        files.open_local(path, stamp)
    assert files.fingerprint(moved) != stamp
    assert not launches


def test_replacement_even_with_identical_bytes_is_not_the_same_version(tmp_path):
    path = tmp_path / "orders.csv"
    second = tmp_path / "replacement.csv"
    for item in (path, second):
        item.write_bytes(b"00127")
    stamp = files.fingerprint(path)
    saved = path.stat()
    os.utime(second, ns=(saved.st_atime_ns, saved.st_mtime_ns))
    second.replace(path)
    assert files.inspect_file(path, stamp) == "changed"


def test_work_folder_uses_identity_without_enumerating_contents(tmp_path, launches):
    folder = tmp_path / "作業 フォルダ"
    folder.mkdir()
    stamp = files.fingerprint(folder)
    (folder / "new file.txt").write_text("example")
    assert files.inspect_file(folder, stamp) == "current"
    files.open_local(folder, stamp)
    assert launches == [str(folder)]
    folder.rename(tmp_path / "moved")
    folder.mkdir()
    assert files.inspect_file(folder, stamp) == "changed"


@pytest.mark.parametrize(
    "name",
    [
        "sample",
        "x.bin",
        "xlsx.exe",
        "x.csv.cmd",
        "x.Bat",
        "x.PS1",
        "x.py",
        "x.pyw",
        "x.js",
        "x.vbs",
        "x.lnk",
        "x.url",
        "x.scf",
        "x.scr",
        "x.msi",
        "x.xlsm",
        "x.html",
    ],
)
def test_default_deny_even_when_selected_directly(tmp_path, launches, name):
    path = tmp_path / name
    path.write_bytes(b"")
    with pytest.raises(ValueError):
        files.fingerprint(path)
    assert files.inspect_file(path, "bad") == "unavailable"
    with pytest.raises(ValueError):
        files.open_local(path, "bad")
    assert not launches


@pytest.mark.parametrize(
    "value",
    [
        r"\\remote\share\demo.csv",
        "//remote/share/demo.csv",
        r"\\?\C:\demo.csv",
        r"\\.\C:\demo.csv",
        r"\\?\UNC\remote\demo.csv",
        "relative.txt",
        "https://example.invalid/a.csv",
    ],
)
def test_nonlocal_and_relative_input_rejected_before_io(monkeypatch, value):
    def no_io(*args, **kwargs):
        pytest.fail("不正な参照を読み取ろうとしました")

    path = Path(value)
    monkeypatch.setattr(Path, "lstat", no_io)
    with pytest.raises(ValueError):
        files.fingerprint(path)


@pytest.mark.parametrize("part", ["file.exe:stream.txt", "NUL.txt", "A.txt ", "com1.csv", "../x.csv"])
def test_no_stream_device_or_ambiguous_paths(tmp_path, part):
    with pytest.raises(ValueError):
        files.fingerprint(tmp_path / part)


def test_symlink_or_junction_anywhere_is_not_followed(tmp_path, monkeypatch, launches):
    parent = tmp_path / "documents"
    parent.mkdir()
    target = parent / "a.txt"
    target.write_text("example")
    stamp = files.fingerprint(target)
    real = Path.lstat

    def fake(path):
        info = real(path)
        if path == parent:
            return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x400)
        return info

    monkeypatch.setattr(Path, "lstat", fake)
    assert files.inspect_file(target, stamp) == "unavailable"
    with pytest.raises(ValueError):
        files.open_local(target, stamp)
    assert not launches


def test_unreadable_or_no_association_is_not_a_success(tmp_path, monkeypatch):
    path = tmp_path / "notes.md"
    path.write_bytes(b"")
    stamp = files.fingerprint(path)

    def fail(*args):
        raise PermissionError("fixture")

    monkeypatch.setattr(os, "startfile", fail, raising=False)
    with pytest.raises(OSError, match="開けません"):
        files.open_local(path, stamp)
    monkeypatch.setattr(Path, "open", fail)
    assert files.inspect_file(path, stamp) == "unavailable"


@pytest.mark.skipif(os.name != "nt", reason="Windows drive mapping")
def test_mapped_network_drive_is_not_read(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "_drive_type", lambda anchor: 4)  # DRIVE_REMOTE
    with pytest.raises(ValueError):
        files.fingerprint(tmp_path / "fiction.csv")


def test_drop_reads_one_unicode_path_and_releases_shell_handle(tmp_path):
    path = tmp_path / "会議の続き.csv"
    finished = []

    def read(handle, index, dest, length):
        assert handle == 233
        if index == 0xFFFFFFFF:
            return 1
        assert index == 0
        if dest is not None:
            assert length == len(str(path)) + 1
            dest.value = str(path)
        return len(str(path))

    shell = SimpleNamespace(DragQueryFileW=read, DragFinish=finished.append)
    assert files._drop_path(shell, 233) == path
    shell.DragQueryFileW = lambda *args: 2
    with pytest.raises(ValueError, match="1つ"):
        files._drop_path(shell, 233)
    assert finished == [233, 233]


windows = pytest.mark.skipif(os.name != "nt", reason="uses real Windows messages")


def _window_of(root):
    user = ctypes.WinDLL("user32")
    user.GetAncestor.restype, user.GetAncestor.argtypes = wt.HWND, (wt.HWND, wt.UINT)
    root.update_idletasks()
    return user.GetAncestor(root.winfo_id(), 2)


def _send_drop(root, path, *, queued):
    """Give the window a list of dropped files, built the way Windows builds it."""
    user, kernel = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    kernel.GlobalAlloc.restype = kernel.GlobalLock.restype = ctypes.c_void_p
    kernel.GlobalAlloc.argtypes = (wt.UINT, ctypes.c_size_t)
    kernel.GlobalLock.argtypes = kernel.GlobalUnlock.argtypes = (ctypes.c_void_p,)
    names = (str(path) + "\0\0").encode("utf-16-le")
    block = kernel.GlobalAlloc(0x42, 20 + len(names))
    start = kernel.GlobalLock(block)
    ctypes.memmove(start, (ctypes.c_uint32 * 5)(20, 0, 0, 0, 1), 20)
    ctypes.memmove(start + 20, names, len(names))
    kernel.GlobalUnlock(block)
    deliver = user.PostMessageW if queued else user.SendMessageW
    deliver.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    deliver(_window_of(root), 0x0233, block, 0)


def _drop_inside_the_event_loop(path):
    """Run in a process of its own: the old hook ended the process here, and that would end pytest too."""
    import tkinter as tk

    root = tk.Tk()
    root.geometry("220x90+60+60")
    root.update()
    got = []
    assert files.install_drop(root, got.append, got.append)
    # Queued, so the hook runs while Tk's own loop is in control, as with a drop by the user.
    _send_drop(root, path, queued=True)
    limit = time.monotonic() + 6

    def watch():
        if got or time.monotonic() > limit:
            root.destroy()
        else:
            root.after(20, watch)

    root.after(20, watch)
    root.mainloop()
    print("dropped:", got[0] if got else None)


@windows
def test_drop_by_the_user_does_not_end_the_app(tmp_path):
    path = tmp_path / "会議の続き.csv"
    path.write_text("x", encoding="utf-8")
    source, tests = Path(files.__file__).parents[1], Path(__file__).parents[1]
    script = (
        "import sys; sys.path[:0] = sys.argv[1:3]; sys.stdout.reconfigure(encoding='utf-8');"
        "from tests.test_work_files import _drop_inside_the_event_loop as run; run(sys.argv[3])"
    )
    done = subprocess.run(
        [sys.executable, "-c", script, str(source), str(tests), str(path)],
        capture_output=True, encoding="utf-8", errors="replace", timeout=60,
    )
    assert done.returncode == 0, done.stderr[-600:]
    assert done.stdout.strip() == f"dropped: {path}"


@windows
def test_drop_waits_for_tk_and_an_ended_registration_delivers_nothing(tk_window, tmp_path):
    def spin(expected=None):
        """Until the calls are as expected. With nothing expected, long enough to see that nothing comes."""
        limit = time.monotonic() + (0.4 if expected is None else 8)
        while time.monotonic() < limit and calls != expected:
            tk_window.update()
            time.sleep(0.01)

    user = ctypes.WinDLL("user32")
    user.GetWindowLongPtrW.restype, user.GetWindowLongPtrW.argtypes = ctypes.c_ssize_t, (wt.HWND, ctypes.c_int)
    accepts = lambda: bool(user.GetWindowLongPtrW(_window_of(tk_window), -20) & 0x10)  # noqa: E731
    first, second = tmp_path / "先.csv", tmp_path / "後.csv"
    calls = []
    remove = files.install_drop(tk_window, calls.append, calls.append)
    assert remove and accepts()
    _send_drop(tk_window, first, queued=False)
    assert not calls  # nothing of the app runs inside the hook
    spin([first])
    assert calls == [first]
    _send_drop(tk_window, second, queued=False)
    again = files.install_drop(tk_window, calls.append, calls.append)
    spin()
    assert calls == [first] and accepts()  # the drop belonged to the registration that was replaced
    _send_drop(tk_window, second, queued=False)
    spin([first, second])
    assert calls == [first, second]
    remove()
    assert accepts()  # a removal function of an older registration leaves the current one alone
    again()
    assert not accepts() and _window_of(tk_window) not in files._hooks

    def once(path):
        calls.append(path)
        last()

    # A callback that ends the registration also ends what was dropped together with it.
    last = files.install_drop(tk_window, once, calls.append)
    _send_drop(tk_window, second, queued=False)
    _send_drop(tk_window, first, queued=False)
    spin([first, second, second])
    spin()
    assert calls == [first, second, second] and not accepts()


def test_mid_read_change_is_not_saved(tmp_path, monkeypatch):
    path = tmp_path / "review.csv"
    path.write_bytes(b"fictional")
    real_digest = files.hashlib.file_digest

    def switch(stream, digest):
        result = real_digest(stream, digest)
        with path.open("ab") as update:
            update.write(b"!")
        return result

    monkeypatch.setattr(files.hashlib, "file_digest", switch)
    with pytest.raises(ValueError, match="読み取り中"):
        files.fingerprint(path)
