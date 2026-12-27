"""Small shared Tk controls for the work home and its editors."""

from __future__ import annotations

import sys
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

INK = "#162f30"
SOFT = "#546b6d"
BRAND = "#006856"
DARK = "#113c38"
MINT = "#dcf2e9"
PAPER = "#ffffff"
BASE = "#f1f5f4"
LINE = "#d5e3df"
ALERT = "#9a3b12"
WARM = "#fff0df"
FONT = "Yu Gothic UI" if sys.platform == "win32" else "TkDefaultFont"


def px(n: int) -> str:
    """A distance designed at 100% zoom, as points, so Tk enlarges it together with the text."""
    return f"{n * 0.75}p"


def dots(widget: tk.Misc, n: int) -> int:
    """The same distance in real screen dots, for arithmetic with measured sizes."""
    return round(n * widget.winfo_fpixels("1i") / 96)


def frame(master, bg=PAPER, **options) -> tk.Frame:
    return tk.Frame(master, bg=bg, **options)


def label(master, text="", *, size=10, bold=False, fg=INK, **kw) -> tk.Label:
    return tk.Label(
        master,
        text=text,
        font=(FONT, size, "bold" if bold else "normal"),
        fg=fg,
        bg=master.cget("bg"),
        anchor=kw.pop("anchor", "w"),
        justify="left",
        bd=0,
        **kw,
    )


def button(master, text, command: Callable, *, kind="plain", **kw) -> tk.Button:
    bg, fg, hover = {
        "primary": (BRAND, PAPER, "#08554a"),
        "quiet": (master.cget("bg"), BRAND, MINT),
        "header": (DARK, PAPER, "#28534e"),
        "plain": (BASE, INK, "#dfebe7"),
        "outline": (PAPER, BRAND, MINT),
        "warn": (WARM, ALERT, "#ffe5ce"),
    }[kind]
    return tk.Button(
        master,
        text=text,
        command=command,
        bg=bg,
        fg=fg,
        activebackground=hover,
        activeforeground=fg,
        padx=kw.pop("padx", px(12)),
        pady=kw.pop("pady", px(5)),
        font=(FONT, 10, "bold" if kind == "primary" else "normal"),
        borderwidth=0,
        cursor="hand2",
        highlightthickness=1,
        highlightbackground=bg,
        highlightcolor="#569aaf",
        relief="flat",
        takefocus=True,
        **kw,
    )


def toggle(master, text, *, size=10, bold=False, fg=INK, padding=0, wraplength=0, **kw) -> ttk.Checkbutton:
    """A check box, or a radio button if it is given a value.

    The classic Tk ones keep a 13-dot mark at every zoom level. Windows draws these to scale.
    """
    kind = ttk.Radiobutton if "value" in kw else ttk.Checkbutton
    bg = master.cget("bg")
    look = (bg, fg, size, bold, padding, wraplength)
    style = "-".join(map(str, look)).replace(".", "_") + ".T" + kind.__name__
    ttk.Style(master).configure(
        style, background=bg, foreground=fg, font=(FONT, size, "bold" if bold else "normal"),
        padding=padding, wraplength=wraplength,
    )
    return kind(master, text=text, style=style, **kw)


def entry(master, value="", **kw) -> ttk.Entry:
    field = ttk.Entry(master, font=(FONT, 11), width=kw.pop("width", 16), **kw)
    if value:
        field.insert(0, value)
    return field


def clear(widget) -> None:
    for child in widget.winfo_children():
        child.destroy()


def lock_editor(win: tk.Toplevel) -> Callable[[], None]:
    """Keep the exact submitted values on screen until the writer replies."""
    states = {}
    pending = list(win.winfo_children())
    while pending:
        child = pending.pop()
        pending.extend(child.winfo_children())
        if child.winfo_class() in (
            "Button", "TButton", "TEntry", "TCombobox", "Text", "TRadiobutton", "TCheckbutton",
        ):
            states[child] = str(child["state"])
            child.configure(state="disabled")
    win._saving = True
    old_title = win.title()
    win.title(old_title + "　保存中…")

    def restore():
        if win.winfo_exists():
            win._saving = False
            win.title(old_title)
            for child, state in states.items():
                if child.winfo_exists():
                    child.configure(state=state)

    return restore


class Scroller(tk.Frame):
    """Use natural height for text and expose a scrollbar only when needed."""

    def __init__(self, master, bg=PAPER):
        super().__init__(master, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, width=1, height=1)
        self.bar = ttk.Scrollbar(self, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self._range)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.body = frame(self.canvas, bg)
        self._item = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self._focused = None
        self.canvas.bind("<Configure>", self._resize)

    def _resize(self, event):
        self.canvas.itemconfigure(self._item, width=event.width)
        if self._focused is not None:
            widget, row = self._focused
            if widget.winfo_exists() and widget.focus_get() == widget:
                self.after_idle(self.reveal, row)

    def watch(self, widget, row=None):
        """Keep the label and its control together during keyboard navigation."""
        target = row if row is not None else widget

        def focused(_event):
            self._focused = widget, target
            self.after_idle(self.reveal, target)

        widget.bind("<FocusIn>", focused, add="+")
        return widget

    def reveal(self, widget):
        if not widget.winfo_exists() or not self.winfo_ismapped():
            return
        self.update_idletasks()
        top = widget.winfo_rooty() - self.canvas.winfo_rooty()
        height = self.canvas.winfo_height()
        bottom = top + widget.winfo_height()
        if top < 4 or bottom > height - 4:
            move = top - 4 if top < 4 or widget.winfo_height() > height - 8 else bottom - height + 4
            offset = self.canvas.canvasy(0) + move
            self.canvas.yview_moveto(max(0, offset) / max(1, self.body.winfo_height()))

    def _range(self, start, end):
        if float(start) <= 0 and float(end) >= 1:
            self.bar.grid_remove()
        else:
            self.bar.grid(row=0, column=1, sticky="ns")
        self.bar.set(start, end)

    def reset(self):
        self._focused = None
        clear(self.body)
        self.canvas.yview_moveto(0)


def scroll_under_pointer(event):
    widget = event.widget
    while isinstance(widget, tk.Misc):
        if isinstance(widget, Scroller):
            if widget.bar.winfo_ismapped():
                widget.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
            break
        widget = widget.master


def modal(root: tk.Misc) -> tk.Misc | None:
    """The window over `root` that holds the keyboard and mouse, or None."""
    name = str(root.tk.call("grab", "current", str(root)))
    while name:
        try:
            window = root.nametowidget(name).winfo_toplevel()
        except KeyError:
            # The list of an open drop-down holds them, and tkinter has no object for that list,
            # so its own `grab_current` fails here. The window the list belongs to stands in.
            name = name.rpartition(".")[0]
        else:
            return None if window is root else window
    return None


def close_list(root: tk.Misc) -> None:
    """Close the list of a drop-down that is open, before another window takes the keyboard.

    On closing, the list gives the keyboard and mouse back to whoever had them when it opened.
    Left open, it does that as soon as it loses the keyboard, and takes them away from the new window.
    """
    name = str(root.tk.call("grab", "current", str(root)))
    if name.endswith(".popdown"):
        try:
            root.tk.call("ttk::combobox::Unpost", name.rpartition(".")[0])
            root.tk.call("ttk::releaseGrab", name)
        except tk.TclError:
            pass  # Tk's own procedures, which another version of Tk may name differently.


def dialog(root: tk.Tk, title: str, width: int = 0) -> tk.Toplevel:
    width = width or dots(root, 570)
    win = tk.Toplevel(root, bg=PAPER)
    win.title(title)
    win.transient(root)
    win.minsize(min(width, root.winfo_screenwidth() - dots(root, 50)), 1)
    # On a low screen the reading area shrinks, so the buttons below it stay on screen.
    win.maxsize(root.winfo_screenwidth(), root.winfo_screenheight() - dots(root, 92))
    def close(_event=None):
        if not getattr(win, "_saving", False):
            win.destroy()

    win.bind("<Escape>", close)
    win.protocol("WM_DELETE_WINDOW", close)
    win.grab_set()
    win.columnconfigure(0, weight=1)

    def center():
        if win.winfo_exists():
            win.update_idletasks()
            w, h = win.winfo_reqwidth(), win.winfo_reqheight()
            screen_w, screen_h = root.winfo_screenwidth(), root.winfo_screenheight()
            w = max(w, width)
            x = min(screen_w - w - dots(root, 12), root.winfo_rootx() + (root.winfo_width() - w) // 2)
            y = min(screen_h - h - dots(root, 92), root.winfo_rooty() + (root.winfo_height() - h) // 2)
            win.geometry(f"+{max(0, x)}+{max(0, y)}")

    win.after_idle(center)
    return win
