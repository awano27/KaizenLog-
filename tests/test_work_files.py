"""Synthetic document references only. Never launch an associated application."""

import os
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


@pytest.mark.skipif(os.name != "nt", reason="Windows native callback ABI")
def test_drag_hook_dispatches_on_tk_and_unhooks_exact_registration(tmp_path, monkeypatch):
    from unittest.mock import Mock

    window = 0x1A343400
    user, shell, common = Mock(), Mock(), Mock()
    dlls = {"user32": user, "shell32": shell, "comctl32": common}
    monkeypatch.setattr(files.ctypes, "WinDLL", dlls.__getitem__)
    user.GetAncestor.return_value = window
    common.SetWindowSubclass.return_value = common.RemoveWindowSubclass.return_value = True
    common.DefSubclassProc.return_value = 7
    root = Mock()
    root.winfo_id.return_value = 101
    calls, queued = [], []
    root.after_idle.side_effect = lambda func, value: queued.append(lambda: func(value))
    path = tmp_path / "work.csv"
    monkeypatch.setattr(files, "_drop_path", lambda *_: path)

    first = files.install_drop(root, calls.append, calls.append)
    user.GetAncestor.assert_called_once_with(101, 2)
    shell.DragAcceptFiles.assert_called_once_with(window, True)
    proc = common.SetWindowSubclass.call_args.args[1]
    assert proc(window, 0x0233, 123, 0, id(root), 0) == 0
    assert not calls
    queued.pop()()
    assert calls == [path]

    assert proc(window, 0x0233, 456, 0, id(root), 0) == 0
    second = files.install_drop(root, calls.append, calls.append)
    first()
    queued.pop()()  # stale event from the first registration
    assert calls == [path]
    common.RemoveWindowSubclass.assert_called_once_with(window, proc, id(root))
    on_message = common.SetWindowSubclass.call_args.args[1]
    assert on_message(window, 0x0082, 0, 0, id(root), 0) == 7
    second()
    assert common.RemoveWindowSubclass.call_count == 2
    assert window not in files._hooks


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
