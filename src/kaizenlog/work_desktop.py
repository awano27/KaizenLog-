"""One Windows helper window per home: second launch, shortcut from any screen, tray icon, notices.

It lives on its own thread with its own message loop. That thread never calls Tk. It only adds
to a queue that the home empties on a timer, so a busy or hung home cannot block Windows.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import struct
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import Literal

from . import work_files
from .vault import atomic_write_text
from .workspace import Board

Event = Literal["show", "quick", "notice", "quit"]
SHORTCUTS = {"Ctrl + Alt + K": (0x3, 0x4B), "Ctrl + Alt + Space": (0x3, 0x20), "Ctrl + Shift + F9": (0x6, 0x78)}

_CLASS = "KaizenLogHomeHelper"
_WM_SHOW, _WM_CALL, _WM_TRAY = 0x8001, 0x8002, 0x8003
_ANSWER = 0x4B5A
_STARTUP_SECONDS, _HUNG_SECONDS = 30, 10
_ICON = (
    "................",
    ".##############.",
    "################",
    "####  ####  ####",
    "####  ###  #####",
    "####  ##  ######",
    "####  #  #######",
    "####    ########",
    "####    ########",
    "####  #  #######",
    "####  ##  ######",
    "####  ###  #####",
    "####  ####  ####",
    "################",
    ".##############.",
    "................",
)


@dataclass(frozen=True)
class Choice:
    """Both start off. A shortcut taken from other apps and a hidden window need the user's say."""

    shortcut: str = ""
    resident: bool = False


def _path(board: Board) -> Path:
    path = board.path.with_name("home-desktop.json")
    work_files.validate_storage(path)
    return path


def load_choice(board: Board) -> Choice:
    try:
        data = json.loads(_path(board).read_text(encoding="utf-8"))
        return Choice(data["shortcut"] if data["shortcut"] in SHORTCUTS else "", data["resident"] is True)
    except (OSError, ValueError, KeyError, TypeError):
        return Choice()


def save_choice(board: Board, choice: Choice) -> None:
    path = _path(board)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(vars(choice), ensure_ascii=False))


def instance_key(config: Path) -> str:
    """Homes for different settings may run side by side."""
    return hashlib.sha256(os.path.normcase(os.path.abspath(config.expanduser())).encode()).hexdigest()[:24]


def _icon_bits() -> bytes:
    """The app has no icon file, so draw a small K: 32x32, 32-bit, bottom row first."""
    ink, paper, clear = b"\x56\x68\x00\xff", b"\xff\xff\xff\xff", b"\0\0\0\0"
    dot = {"#": ink, " ": paper, ".": clear}
    rows = [b"".join(dot[c] * 2 for c in row) for row in reversed(_ICON)]
    head = struct.pack("<IiiHHIIiiII", 40, 32, 64, 1, 32, 0, 0, 0, 0, 0, 0)
    return head + b"".join(row * 2 for row in rows) + bytes(32 * 4)


if os.name == "nt":
    from ctypes import wintypes as wt

    _LRESULT = ctypes.c_ssize_t
    _WNDPROC = ctypes.WINFUNCTYPE(_LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

    class _WNDCLASS(ctypes.Structure):
        _fields_ = [
            ("style", wt.UINT), ("proc", _WNDPROC), ("extra", ctypes.c_int), ("window_extra", ctypes.c_int),
            ("instance", wt.HINSTANCE), ("icon", wt.HICON), ("cursor", wt.HANDLE), ("brush", wt.HBRUSH),
            ("menu", wt.LPCWSTR), ("name", wt.LPCWSTR),
        ]

    class _NOTIFY(ctypes.Structure):
        _fields_ = [
            ("size", wt.DWORD), ("hwnd", wt.HWND), ("id", wt.UINT), ("flags", wt.UINT), ("message", wt.UINT),
            ("icon", wt.HICON), ("tip", wt.WCHAR * 128), ("state", wt.DWORD), ("state_mask", wt.DWORD),
            ("info", wt.WCHAR * 256), ("version", wt.UINT), ("title", wt.WCHAR * 64), ("info_flags", wt.DWORD),
            ("guid", ctypes.c_byte * 16), ("balloon_icon", wt.HICON),
        ]

    def _api(library: str, name: str, result, *arguments):
        function = getattr(ctypes.WinDLL(library, use_last_error=True), name)
        function.restype, function.argtypes = result, arguments
        return function

    _create_mutex = _api("kernel32", "CreateMutexW", wt.HANDLE, wt.LPVOID, wt.BOOL, wt.LPCWSTR)
    _close_handle = _api("kernel32", "CloseHandle", wt.BOOL, wt.HANDLE)
    _module = _api("kernel32", "GetModuleHandleW", wt.HMODULE, wt.LPCWSTR)
    _register_class = _api("user32", "RegisterClassW", wt.ATOM, ctypes.POINTER(_WNDCLASS))
    _create_window = _api(
        "user32", "CreateWindowExW", wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
        *[ctypes.c_int] * 4, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
    )
    _destroy_window = _api("user32", "DestroyWindow", wt.BOOL, wt.HWND)
    _default_proc = _api("user32", "DefWindowProcW", _LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    _get_message = _api("user32", "GetMessageW", ctypes.c_int, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
    _dispatch = _api("user32", "DispatchMessageW", _LRESULT, ctypes.POINTER(wt.MSG))
    _quit_loop = _api("user32", "PostQuitMessage", None, ctypes.c_int)
    _post = _api("user32", "PostMessageW", wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    _send = _api(
        "user32", "SendMessageTimeoutW", _LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM,
        wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t),
    )
    _find_window = _api("user32", "FindWindowW", wt.HWND, wt.LPCWSTR, wt.LPCWSTR)
    _window_process = _api("user32", "GetWindowThreadProcessId", wt.DWORD, wt.HWND, ctypes.POINTER(wt.DWORD))
    _allow_foreground = _api("user32", "AllowSetForegroundWindow", wt.BOOL, wt.DWORD)
    _get_foreground = _api("user32", "GetForegroundWindow", wt.HWND)
    _set_foreground = _api("user32", "SetForegroundWindow", wt.BOOL, wt.HWND)
    _ancestor = _api("user32", "GetAncestor", wt.HWND, wt.HWND, wt.UINT)
    _last_popup = _api("user32", "GetLastActivePopup", wt.HWND, wt.HWND)
    _is_enabled = _api("user32", "IsWindowEnabled", wt.BOOL, wt.HWND)
    _register_hotkey = _api("user32", "RegisterHotKey", wt.BOOL, wt.HWND, ctypes.c_int, wt.UINT, wt.UINT)
    _unregister_hotkey = _api("user32", "UnregisterHotKey", wt.BOOL, wt.HWND, ctypes.c_int)
    _named_message = _api("user32", "RegisterWindowMessageW", wt.UINT, wt.LPCWSTR)
    _create_icon = _api(
        "user32", "CreateIconFromResourceEx", wt.HICON, ctypes.c_char_p, wt.DWORD, wt.BOOL, wt.DWORD,
        ctypes.c_int, ctypes.c_int, wt.UINT,
    )
    _destroy_icon = _api("user32", "DestroyIcon", wt.BOOL, wt.HICON)
    _create_menu = _api("user32", "CreatePopupMenu", wt.HMENU)
    _append_menu = _api("user32", "AppendMenuW", wt.BOOL, wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR)
    _track_menu = _api(
        "user32", "TrackPopupMenu", wt.BOOL, wt.HMENU, wt.UINT, *[ctypes.c_int] * 3, wt.HWND, wt.LPVOID,
    )
    _destroy_menu = _api("user32", "DestroyMenu", wt.BOOL, wt.HMENU)
    _cursor = _api("user32", "GetCursorPos", wt.BOOL, ctypes.POINTER(wt.POINT))
    _tray_icon = _api("shell32", "Shell_NotifyIconW", wt.BOOL, wt.DWORD, ctypes.POINTER(_NOTIFY))


def enter(key: str, wait: float = 6) -> int | None:
    """Reserve this home for the life of the process, or bring the running one to the front.

    None means the running home took over. If it does not answer, open this one anyway:
    a stuck process must not keep the user out. Zero stands for running without the lock.
    """
    limit = time.monotonic() + wait
    while True:
        ctypes.set_last_error(0)
        handle = _create_mutex(None, False, f"Local\\KaizenLogHome-{key}")
        if not handle or ctypes.get_last_error() != 183:  # ERROR_ALREADY_EXISTS
            return handle or 0
        _close_handle(handle)
        hwnd = _find_window(_CLASS, key)
        if hwnd:
            owner, answer = wt.DWORD(), ctypes.c_size_t()
            _window_process(hwnd, ctypes.byref(owner))
            _allow_foreground(owner)
            if _send(hwnd, _WM_SHOW, 0, 0, 2, 2000, ctypes.byref(answer)):
                return None if answer.value == _ANSWER else 0
        if time.monotonic() > limit:
            return 0
        # The other launch may still be opening its window, or closing it.
        time.sleep(0.05)


def leave(handle: int | None) -> None:
    if handle:
        _close_handle(handle)


def bring_forward(widget) -> None:
    """To the front, or the message or file chooser that is open over it."""
    if os.name == "nt":
        widget.update_idletasks()
        _set_foreground(_last_popup(_ancestor(widget.winfo_id(), 2)))


def blocked(widget) -> bool:
    """A message or a file chooser of Windows is open over the window and has to be answered first."""
    return os.name == "nt" and not _is_enabled(_ancestor(widget.winfo_id(), 2))


def return_to(window: int) -> None:
    if os.name == "nt" and window:
        _set_foreground(window)


class Desktop:
    def __init__(self, key: str):
        self.key = key
        self._events: SimpleQueue[tuple[Event, int]] = SimpleQueue()
        self._calls: SimpleQueue[tuple[Callable[[], object], list]] = SimpleQueue()
        self._ready = threading.Event()
        self._hwnd = 0
        self._icon = 0
        self._shown = self._resident = False
        self._shortcut = ""
        self._alive_until = time.monotonic() + _STARTUP_SECONDS
        self._thread = threading.Thread(target=self._loop, name="kaizenlog-desktop", daemon=True)

    def start(self) -> bool:
        self._thread.start()
        self._ready.wait(5)
        return bool(self._hwnd)

    def events(self) -> list[tuple[Event, int]]:
        """Called often by the home. That also tells a second launch that this one still responds."""
        self._alive_until = time.monotonic() + _HUNG_SECONDS
        found = []
        while True:
            try:
                found.append(self._events.get_nowait())
            except Empty:
                return found

    def forget_notice(self) -> None:
        """The user is looking at the home again, so an icon that only carried a notice can go.

        Until then it stays: a notice that Windows held back or that went unread still has a way in.
        """
        if self._hwnd and self._shown and not self._resident:
            # Not waited for. The home says this on every poll, and a taskbar that has stopped
            # answering must not stop the home with it.
            self._calls.put((lambda: self._resident or self._hide_icon(), []))
            _post(self._hwnd, _WM_CALL, 0, 0)

    def apply(self, choice: Choice) -> bool:
        """False if another app already uses the shortcut. The rest of the choice still applies."""
        return bool(self._call(lambda: self._apply(choice)))

    def notify(self, title: str, text: str) -> bool:
        return bool(self._call(lambda: self._notify(title, text)))

    def in_front(self) -> bool:
        """The window the user is working in belongs to this app. The icon's own menu does not count."""
        window, process = _get_foreground(), wt.DWORD()
        _window_process(window, ctypes.byref(process))
        return process.value == os.getpid() and window != self._hwnd

    @property
    def waiting(self) -> bool:
        """An icon is there to come back through."""
        return self._resident and self._shown

    def close(self) -> None:
        self._call(lambda: _destroy_window(self._hwnd))
        self._thread.join(3)

    def _call(self, action: Callable[[], object]) -> object:
        """Shortcuts and icons belong to the thread that made the window, so run the action there."""
        if not self._hwnd:
            return None
        reply: list = []
        self._calls.put((action, reply))
        _send(self._hwnd, _WM_CALL, 0, 0, 2, 3000, None)
        return reply[0] if reply else None

    def _loop(self) -> None:
        module = _module(None)
        self._restarted = _named_message("TaskbarCreated")
        # The class outlives each helper, so registering it again fails harmlessly.
        _register_class(ctypes.byref(_WNDCLASS(proc=_route, instance=module, name=_CLASS)))
        # Hidden, but not message-only: those do not hear that the taskbar restarted.
        hwnd = _create_window(0x80, _CLASS, self.key, 0x80000000, 0, 0, 0, 0, None, None, module, None)
        if hwnd:
            _HELPERS[hwnd] = self
            self._hwnd = hwnd
        self._ready.set()
        message = wt.MSG()
        while self._hwnd and _get_message(ctypes.byref(message), None, 0, 0) > 0:
            _dispatch(ctypes.byref(message))

    def _handle(self, message: int, lparam: int) -> int | None:
        """The answer for Windows, or None to leave the message to its default handling."""
        if message == _WM_SHOW:
            if time.monotonic() > self._alive_until:
                return 0
            self._events.put(("show", 0))
            return _ANSWER
        if message == _WM_CALL:
            while not self._calls.empty():
                action, reply = self._calls.get()
                reply.append(action())
            return 1
        if message == 0x0312:  # WM_HOTKEY
            self._events.put(("quick", _get_foreground() or 0))
            return 0
        if message == _WM_TRAY:
            self._pressed(lparam & 0xFFFF)
            return 0
        if message == self._restarted and (self._shown or self._resident):
            self._shown = False
            self._show_icon()
            return 0
        if message == 0x0002:  # WM_DESTROY
            self._hide_icon()
            self._set_shortcut("")
            _HELPERS.pop(self._hwnd, None)
            self._hwnd = 0
            _quit_loop(0)
            return 0
        return None

    def _pressed(self, event: int) -> None:
        if event in (0x0400, 0x0401):  # click, or Enter and Space from the keyboard
            self._events.put(("show", 0))
        elif event == 0x007B:  # WM_CONTEXTMENU
            self._menu()
        elif event == 0x0405:  # notice clicked
            self._events.put(("notice", 0))

    def _menu(self) -> None:
        menu = _create_menu()
        choices: dict[int, Event] = {1: "show", 2: "quick", 3: "quit"}
        for key, text in ((1, "ホームを開く"), (2, "一行メモを残す"), (3, "KaizenLog を終了")):
            _append_menu(menu, 0, key, text)
        point = wt.POINT()
        _cursor(ctypes.byref(point))
        # Without these two calls the menu stays open after a click elsewhere.
        _set_foreground(self._hwnd)
        chosen = choices.get(_track_menu(menu, 0x0102, point.x, point.y, 0, self._hwnd, None))
        _post(self._hwnd, 0, 0, 0)
        _destroy_menu(menu)
        if chosen:
            self._events.put((chosen, 0))

    def _apply(self, choice: Choice) -> bool:
        self._resident = choice.resident
        if choice.resident:
            self._show_icon()
        else:
            self._hide_icon()
        return self._set_shortcut(choice.shortcut)

    def _set_shortcut(self, name: str) -> bool:
        if name != self._shortcut:
            if self._shortcut:
                _unregister_hotkey(self._hwnd, 1)
            self._shortcut = ""
            if name:
                modifiers, key = SHORTCUTS[name]
                if not _register_hotkey(self._hwnd, 1, modifiers | 0x4000, key):
                    return False
            self._shortcut = name
        return True

    def _entry(self, flags: int, **fields) -> _NOTIFY:
        return _NOTIFY(size=ctypes.sizeof(_NOTIFY), hwnd=self._hwnd, id=1, flags=flags, **fields)

    def _show_icon(self) -> bool:
        if not self._shown:
            bits = _icon_bits()
            self._icon = self._icon or _create_icon(bits, len(bits), True, 0x30000, 32, 32, 0) or 0
            entry = self._entry(0x87, message=_WM_TRAY, icon=self._icon, tip="KaizenLog")
            self._shown = bool(_tray_icon(0, ctypes.byref(entry)))
            if self._shown:
                _tray_icon(4, ctypes.byref(self._entry(0, version=4)))
        return self._shown

    def _hide_icon(self) -> None:
        if self._shown:
            _tray_icon(2, ctypes.byref(self._entry(0)))
            self._shown = False
        if self._icon:
            _destroy_icon(self._icon)
            self._icon = 0

    def _notify(self, title: str, text: str) -> bool:
        if not self._show_icon():
            return False
        # Stay quiet during the hours and full-screen apps that the user set aside in Windows.
        entry = self._entry(0x10, title=title[:63], info=text[:255], info_flags=0xA4, balloon_icon=self._icon)
        return bool(_tray_icon(1, ctypes.byref(entry)))


_HELPERS: dict[int, Desktop] = {}

if os.name == "nt":

    @_WNDPROC
    def _route(hwnd, message, wparam, lparam):
        helper = _HELPERS.get(hwnd)
        answer = helper._handle(message, lparam) if helper else None
        return _default_proc(hwnd, message, wparam, lparam) if answer is None else answer
