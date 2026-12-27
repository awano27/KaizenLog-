"""Local document references and a Windows drop target for the work home."""

from __future__ import annotations

import ctypes
import hashlib
import os
import re
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Literal

FileState = Literal["current", "changed", "missing", "unavailable"]
_DOCUMENTS = {
    ".csv",
    ".tsv",
    ".txt",
    ".md",
    ".log",
    ".json",
    ".pdf",
    ".xlsx",
    ".docx",
    ".pptx",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".bmp",
    ".webp",
}
_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])$", re.IGNORECASE)


def _drive_type(anchor: str) -> int:
    get_type = ctypes.windll.kernel32.GetDriveTypeW
    get_type.argtypes = (ctypes.c_wchar_p,)
    get_type.restype = ctypes.c_uint
    return get_type(anchor)


def _walk_local(path: Path, *, allow_missing=False) -> os.stat_result | None:
    # Check the spelling and drive *before* resolve/stat to avoid contacting a
    # share. Walk from the root so a junction cannot redirect the next lookup.
    if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
        raise ValueError("このPCにあるファイルかフォルダを選んでください。")
    if os.name == "nt" and (
        not re.fullmatch(r"[a-zA-Z]:", path.drive) or _drive_type(path.anchor) not in (2, 3, 5, 6)
    ):
        raise ValueError("ネットワークドライブや特殊な場所は指定できません。")
    current = Path(path.anchor)
    info = None
    missing = False
    for part in path.parts[1:]:
        if (
            part != part.rstrip(" .")
            or any(c in '<>:"|?*\\' or ord(c) < 32 for c in part)
            or _RESERVED.fullmatch(part.split(".", 1)[0].rstrip())
        ):
            raise ValueError("この名前のファイルやフォルダは指定できません。")
        current /= part
        if missing:
            continue
        try:
            info = current.lstat()
        except FileNotFoundError:
            if not allow_missing:
                raise
            missing = True
            continue
        attrs = getattr(info, "st_file_attributes", 0)
        if stat.S_ISLNK(info.st_mode) or attrs & (
            stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_OFFLINE
        ):
            raise ValueError("リンクやオンライン専用の項目は開けません。ローカルの実体を選んでください。")
    if current == Path(path.anchor):
        raise ValueError("ドライブ直下ではなく作業フォルダを選んでください。")
    return None if missing else info


def validate_storage(path: Path, *, directory=False) -> None:
    """Reject redirects before creating local storage, including a missing leaf."""
    info = _walk_local(path, allow_missing=True)
    if info is not None and not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode):
        raise ValueError("保存先のフォルダーまたはファイルを確認してください。")


def _local_stat(path: Path) -> os.stat_result:
    info = _walk_local(path)
    assert info is not None
    if not stat.S_ISDIR(info.st_mode) and (
        not stat.S_ISREG(info.st_mode) or path.suffix.lower() not in _DOCUMENTS
    ):
        raise ValueError("対応する文書（CSV、Excel、PDF、テキストなど）か作業フォルダを選んでください。")
    return info


def _version(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def fingerprint(path: Path) -> str:
    """Bind results to one path, file identity and version. Never store file bytes."""
    path = Path(path)
    info = _local_stat(path)
    identity = os.path.normcase(str(path)), info.st_dev, info.st_ino
    digest = hashlib.sha256(repr(identity).encode("utf-8"))
    if stat.S_ISDIR(info.st_mode):
        return "dir:" + digest.hexdigest()
    expected = _version(info)
    digest.update(repr(expected).encode("ascii"))
    with path.open("rb") as stream:
        if _version(os.fstat(stream.fileno())) != expected:
            raise ValueError("ファイルが変更されました。もう一度選んでください。")
        hashlib.file_digest(stream, lambda: digest)
    if _version(_local_stat(path)) != expected:
        raise ValueError("読み取り中にファイルが変更されました。もう一度選んでください。")
    return "file:" + digest.hexdigest()


def inspect_version(path: Path, stamp: str) -> tuple[FileState, str]:
    """Keep the observed version together with the status shown for approval."""
    try:
        actual = fingerprint(path)
        return ("current" if actual == stamp else "changed"), actual
    except (FileNotFoundError, NotADirectoryError):
        return "missing", ""
    except (OSError, ValueError):
        return "unavailable", ""


def inspect_file(path: Path, stamp: str) -> FileState:
    return inspect_version(path, stamp)[0]


def open_local(path: Path, stamp: str) -> None:
    """Only call from an explicit user action. Never pass paths to a shell command."""
    state = inspect_file(path, stamp)
    if state == "changed":
        raise ValueError("対象が変更されました。新しい版を選び直してください。")
    if state == "missing":
        raise ValueError("対象が見つかりません。移動先を選び直してください。")
    if state != "current":
        raise ValueError("読み取り可能なローカル文書か作業フォルダを選び直してください。")
    launch = getattr(os, "startfile", None)
    if launch is None:
        raise OSError("関連付けたアプリで開く操作は Windows で利用できます。")
    try:
        launch(str(path), "open")
    except OSError as exc:
        raise OSError("開けませんでした。ファイルの関連付けとアクセス権を確認してください。") from exc


def _drop_path(shell, handle: int) -> Path:
    """Copy one UTF-16 path before giving the HDROP back to Windows."""
    try:
        if shell.DragQueryFileW(handle, 0xFFFFFFFF, None, 0) != 1:
            raise ValueError("一度に1つのファイルかフォルダを置いてください。")
        length = shell.DragQueryFileW(handle, 0, None, 0)
        if not 0 < length <= 32767:
            raise ValueError("ファイル名を取得できませんでした。")
        buffer = ctypes.create_unicode_buffer(length + 1)
        if shell.DragQueryFileW(handle, 0, buffer, length + 1) != length:
            raise ValueError("ファイル名を取得できませんでした。")
        return Path(buffer.value)
    finally:
        shell.DragFinish(handle)


# The removal closure keeps the native callback alive until unsubclassing.
_hooks: dict[int, Callable[[], None]] = {}
_DROP_POLL_MS = 100


def install_drop(
    root,
    on_drop: Callable[[Path], None],
    on_error: Callable[[str], None],
) -> Callable[[], None] | None:
    """Register on Tk's outer HWND, returning an idempotent unregister function."""
    if os.name != "nt":
        return None
    from ctypes import wintypes as wt

    wm_dropfiles, wm_ncdestroy = 0x0233, 0x0082
    uint_ptr, lresult = ctypes.c_size_t, ctypes.c_ssize_t
    proc_args = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    subclass = ctypes.WINFUNCTYPE(lresult, *proc_args, uint_ptr, uint_ptr)
    try:
        user = ctypes.WinDLL("user32")
        shell = ctypes.WinDLL("shell32")
        common = ctypes.WinDLL("comctl32")
        user.GetAncestor.argtypes = (wt.HWND, wt.UINT)
        user.GetAncestor.restype = wt.HWND
        shell.DragAcceptFiles.argtypes = (wt.HWND, wt.BOOL)
        shell.DragAcceptFiles.restype = None
        shell.DragQueryFileW.argtypes = (wt.HANDLE, wt.UINT, wt.LPWSTR, wt.UINT)
        shell.DragQueryFileW.restype = wt.UINT
        shell.DragFinish.argtypes = (wt.HANDLE,)
        shell.DragFinish.restype = None
        common.SetWindowSubclass.argtypes = (wt.HWND, subclass, uint_ptr, uint_ptr)
        common.SetWindowSubclass.restype = wt.BOOL
        common.RemoveWindowSubclass.argtypes = (wt.HWND, subclass, uint_ptr)
        common.RemoveWindowSubclass.restype = wt.BOOL
        common.DefSubclassProc.argtypes = proc_args
        common.DefSubclassProc.restype = lresult
    except (AttributeError, OSError):
        return None

    root.update_idletasks()
    hwnd = user.GetAncestor(root.winfo_id(), 2)  # GA_ROOT, Tk wrapper window
    if not hwnd:
        return None
    if hwnd in _hooks:
        _hooks[hwnd]()
        if hwnd in _hooks:
            return None
    key = id(root)
    dropped: list[Path | str] = []

    def remove() -> None:
        if _hooks.get(hwnd) is remove:
            shell.DragAcceptFiles(hwnd, False)
            if common.RemoveWindowSubclass(hwnd, proc, key):
                _hooks.pop(hwnd, None)

    def deliver() -> None:
        # Ends by itself once this registration is gone: `remove` can run inside the hook.
        if _hooks.get(hwnd) is not remove:
            return
        root.after(_DROP_POLL_MS, deliver)
        while dropped and _hooks.get(hwnd) is remove:
            result = dropped.pop(0)
            if isinstance(result, Path):
                on_drop(result)
            else:
                on_error(result)

    @subclass
    def proc(window, message, wparam, lparam, subclass_id, data):
        if message == wm_dropfiles:
            try:
                result = _drop_path(shell, wparam)
            except (OSError, ValueError) as exc:
                result = str(exc)
            # Nothing of Tk in here, not even `after_idle`. Windows calls this hook while Tk
            # is running. A Tk call made from inside it leaves Tk without Python's thread
            # state, and the next callback ends the whole process. So the result waits for
            # Tk's own timer. No file I/O, dialogs or application actions here either.
            dropped.append(result)
            return 0
        if message == wm_ncdestroy:
            remove()
        return common.DefSubclassProc(window, message, wparam, lparam)

    if not common.SetWindowSubclass(hwnd, proc, key, 0):
        return None
    _hooks[hwnd] = remove
    shell.DragAcceptFiles(hwnd, True)
    root.after(_DROP_POLL_MS, deliver)
    return remove
