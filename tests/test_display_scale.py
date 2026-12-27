"""Text must stay sharp, and every control whole, when Windows enlarges the display."""

import os
import subprocess
import sys

import pytest

from tests.test_workspace_home import desktop, settle  # noqa: F401


@pytest.fixture(params=(1, 1.25, 1.5, 2))
def zoom(request, tk_host, monkeypatch):
    # Room for 200% even on a small CI display. The home window reads the size as it opens.
    monkeypatch.setattr("tkinter.Misc.winfo_screenwidth", lambda _: 3840)
    monkeypatch.setattr("tkinter.Misc.winfo_screenheight", lambda _: 2160)
    before = tk_host.tk.call("tk", "scaling")
    tk_host.tk.call("tk", "scaling", request.param * 96 / 72)
    yield request.param
    tk_host.tk.call("tk", "scaling", before)


def cut(window):
    """Texts, buttons and choices that got less room than they need, or stick out of the window."""
    window.update()
    left, top = window.winfo_rootx(), window.winfo_rooty()
    right, bottom = left + window.winfo_width(), top + window.winfo_height()
    found, todo = [], [(window, False)]
    while todo:
        parent, scrolls = todo.pop()
        for child in parent.winfo_children():
            kind = child.winfo_class()
            if kind == "Toplevel" or not child.winfo_ismapped():
                continue
            todo.append((child, scrolls or kind == "Canvas"))
            if kind not in ("Label", "TLabel", "Button", "TButton", "TCheckbutton", "TRadiobutton"):
                continue
            x, y = child.winfo_rootx(), child.winfo_rooty()
            if (
                child.winfo_width() < child.winfo_reqwidth()
                or child.winfo_height() < child.winfo_reqheight()
                or x < left
                or x + child.winfo_width() > right
                or (not scrolls and y + child.winfo_height() > bottom)
            ):
                found.append(child.cget("text"))
    return found


def test_smallest_window_and_dialogs_keep_their_controls(zoom, desktop):  # noqa: F811
    view, _ = desktop
    root = view.workspace.root
    root.maxsize(3840, 2160)
    view.show_setup_entry()
    home = view.workspace
    home.try_sample_button.invoke()
    settle(home)
    root.deiconify()
    assert root.minsize() == pytest.approx((820 * zoom, 550 * zoom), rel=0.01)
    root.geometry("{}x{}".format(*root.minsize()))
    root.update()
    assert (root.winfo_width(), root.winfo_height()) == root.minsize()
    assert not cut(root)

    home.draft_buttons["daily"].invoke()
    settle(home)
    draft = home.drafts.win
    draft.update()
    assert draft.winfo_width() >= 680 * zoom
    assert not cut(draft)
    draft.destroy()

    home.resume_button.invoke()
    settle(home)
    home.check_entry.insert(0, "ii" + "見積書の合計金額が一致するかを確認" * 4)
    home.add_button.invoke()
    settle(home)
    home.check_buttons[home.selected.checks[-1].id].invoke()
    settle(home)
    editor = home.editor.win
    editor.update()
    assert editor.winfo_width() >= 610 * zoom
    assert not cut(editor)


@pytest.mark.parametrize("zoom", (1.25,), indirect=True)
def test_draft_buttons_stay_on_a_low_laptop_screen(zoom, desktop, monkeypatch):  # noqa: F811
    view, _ = desktop
    home = view.workspace
    room = 768
    monkeypatch.setattr("tkinter.Misc.winfo_screenwidth", lambda _: 1366)
    monkeypatch.setattr("tkinter.Misc.winfo_screenheight", lambda _: room)
    view.show_setup_entry()
    home.try_sample_button.invoke()
    settle(home)
    home.root.deiconify()
    home.draft_buttons["daily"].invoke()
    settle(home)
    draft = home.drafts
    draft.win.update()
    assert draft.win.winfo_height() < room - 100
    assert not cut(draft.win)
    assert draft.text.winfo_height() > 40


@pytest.mark.skipif(sys.platform != "win32", reason="Windows display setting")
@pytest.mark.parametrize("already_set", (False, True))
def test_first_window_opens_at_the_display_resolution(tmp_path, already_set):
    script = """
import ctypes, sys, tkinter
from kaizenlog import home_gui
if sys.argv[1] == "True":
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
def first_window(*args, **kwargs):
    level = ctypes.c_int()
    ctypes.windll.shcore.GetProcessDpiAwareness(0, ctypes.byref(level))
    print("awareness", level.value)
    raise SystemExit
tkinter.Tk = first_window
home_gui.main(["--sample"])
"""
    run = subprocess.run(
        [sys.executable, "-c", script, str(already_set)],
        capture_output=True, text=True, timeout=60, cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": os.path.abspath("src")},
    )
    assert "awareness 1" in run.stdout, run.stderr
