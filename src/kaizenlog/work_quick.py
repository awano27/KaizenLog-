"""Reach the home from any screen: a one-line note, notices, and waiting in the notification area."""

from __future__ import annotations

import time
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from . import work_return
from .work_desktop import (
    SHORTCUTS,
    Choice,
    Desktop,
    blocked,
    bring_forward,
    load_choice,
    return_to,
    save_choice,
)
from .work_drafts import _cleaner
from .work_ui import (
    ALERT,
    BRAND,
    FONT,
    PAPER,
    SOFT,
    button,
    close_list,
    dialog,
    dots,
    entry,
    frame,
    label,
    modal,
    px,
    toggle,
)

if TYPE_CHECKING:
    from .work_home import WorkHome
    from .workspace import Task

_POLL_MS = 100
_CONFIRM_MS = 700
_OPEN_WAIT = 5.0
_TAKEN = "ショートカット {} は、ほかのアプリが使っています。「呼び出し・通知」で別のキーを選べます。"


class DesktopLink:
    def __init__(self, home: WorkHome, desktop: Desktop, on_show: Callable[[], None] = lambda: None):
        self.home, self.desktop, self.root, self.on_show = home, desktop, home.root, on_show
        self.choice = Choice()
        self.quick: QuickNote | None = None
        self.typed = ""
        self.quitting = False
        self._told_hidden = False
        self._due_id = ""
        self._opening = ""
        self._open_until = 0.0
        self._timer = self.root.after(_POLL_MS, self._poll)

    def stop(self):
        self.root.after_cancel(self._timer)

    def start(self) -> str:
        """Use the saved choice of this record. Fictional data never takes a shortcut from other apps."""
        home = self.home
        self.choice = Choice() if home.sample else load_choice(home.board)
        return "" if self.desktop.apply(self.choice) else _TAKEN.format(self.choice.shortcut)

    def change(self, choice: Choice) -> str:
        """Keep the working choice if the new one cannot be used or saved."""
        if not self.desktop.apply(choice):
            self.desktop.apply(self.choice)
            return "このショートカットは、ほかのアプリが使っています。別のキーを選んでください。"
        try:
            save_choice(self.home.board, choice)
        except (OSError, ValueError) as exc:
            self.desktop.apply(self.choice)
            return f"設定を保存できませんでした。 {exc}"
        self.choice = choice
        return ""

    def _poll(self):
        self._timer = self.root.after(_POLL_MS, self._poll)
        for event, window in self.desktop.events():
            if event == "show":
                self.show()
                self.on_show()
            elif event == "quick":
                self.note(window)
            elif event == "notice":
                self.show()
                self._opening, self._due_id = self._due_id, ""
                self._open_until = time.monotonic() + _OPEN_WAIT
            else:
                self.quit()
                return
        if self._at_home():
            self.desktop.forget_notice()
        if self._opening:
            self._open_due()

    def _at_home(self) -> bool:
        """The user is looking at the home, whose list and status line say what a notice would."""
        return self.desktop.in_front() and not self.quick and not self.home._details_visible

    def show(self):
        front = modal(self.root) or self.root
        field = front.focus_lastfor()
        if self.root.state() in ("withdrawn", "iconic"):
            self.root.deiconify()
        self.root.lift()
        bring_forward(front)
        # Showing the window moves the keyboard to the window itself, where typing goes nowhere.
        field.focus_set()

    def note(self, window: int):
        home = self.home
        close_list(self.root)
        if not home.board or home.sample:
            self.show()
        elif self.quick and self.quick.state != "saved":
            self.quick.focus()
        else:
            if self.quick:
                # It only confirms the last memo and takes no more text. The user wants to write the next one.
                self.quick.close()
            self.quick = QuickNote(self, window)

    def announce(self, tasks: list[Task]):
        """Say it outside the app too, unless the user is looking at the home, which says it itself."""
        if not self._at_home():
            self._due_id = tasks[0].id
            words = work_return.notice([task.title for task in tasks], _cleaner(self.home.board))
            self.desktop.notify("戻る時刻です", words)

    def _open_due(self):
        """Select the job of the notice that was pressed, once the home is free. Tried again on each poll."""
        home = self.home
        if self.quick:
            # A notice can come while the note is being written. The note is finished first,
            # however long that takes, and the job opens once it is closed.
            self._open_until = time.monotonic() + _OPEN_WAIT
            return
        if self._covered():
            self._opening = ""  # Only the window came forward. Nothing changes behind what is open.
            return
        if home.busy:
            if time.monotonic() > self._open_until:
                self._opening = ""  # By now the user has gone on to something else in the home.
            return
        due, self._opening = self._opening, ""
        # A notice can be pressed long after it came, when its job is finished or has a new time.
        if not home.board or due not in home._due:
            return
        if home._details_visible:
            # As with its own "ホームに戻る": the journal stays as it is behind the home.
            # The home reads its jobs again, so the job is selected on a later poll.
            home.show_home()
            self._opening, self._open_until = due, time.monotonic() + _OPEN_WAIT
            return
        if all(task.id != due for task in home._group):
            # A search, a filter or the list of finished jobs hides it.
            home.completed = False
            home._reset_search()
        home.refresh(due)

    def _covered(self) -> bool:
        """An editor, a question of the home or a message of Windows is open over it, to be answered first."""
        return bool(modal(self.root)) or self.home._prompting or blocked(self.root)

    def _note_stays(self) -> bool:
        """Before the app closes, an open note is closed too, unless it holds text that is not saved."""
        note = self.quick
        if note and (note.state == "saving" or (note.state == "typing" and note.memo.get().strip())):
            # Its text would go with the app, so the note comes forward to be saved or closed first.
            # While it is saving too: a save that fails puts the text back for another try.
            note.hold()
            return True
        if note:
            note.close()
        return False

    def hide(self) -> bool:
        """Closing the window keeps the home waiting, only where the user asked for that."""
        if self._note_stays():
            return True
        if not self.choice.resident or self.quitting or self.home.sample or not self.desktop.waiting:
            return False
        if modal(self.root):
            self.show()
            return True
        if self.home._keep_typed():
            return False
        self.root.withdraw()
        if not self._told_hidden:
            self._told_hidden = True
            self._due_id = ""
            self.desktop.notify("KaizenLog は通知領域で待っています", "終了するには、アイコンを右クリックします。")
        return True

    def quit(self):
        if self._note_stays():
            return
        if self._covered():
            self.show()
            self.home.feedback("開いている画面を閉じてから、もう一度終了してください。", error=True)
            return
        self.quitting = True
        self.root.event_generate("<<CloseWorkHome>>")
        self.quitting = False

    def settings(self):
        if not modal(self.root):
            self.editor = DesktopSettings(self)


class QuickNote:
    """Opens over the app in use and gives the keyboard back to it after saving."""

    def __init__(self, link: DesktopLink, window: int):
        self.link, self.home, self.window = link, link.home, window
        self.intent = uuid4().hex
        self.state: Literal["typing", "saving", "saved"] = "typing"
        root = link.root
        win = self.win = tk.Toplevel(root, bg=PAPER)
        win.withdraw()
        win.title("KaizenLog　一行で中断を残す")
        win.attributes("-topmost", True)
        win.resizable(False, False)
        win.columnconfigure(0, weight=1)
        # An open editor holds the keyboard. Borrow it, and hand it back on closing.
        self.editor = modal(root)
        body = frame(win, padx=px(18), pady=px(14))
        body.grid(sticky="nsew")
        body.columnconfigure(0, weight=1)
        self.memo = entry(body, link.typed, width=46)
        self.memo.grid(row=0, column=0, columnspan=3, sticky="ew", ipady=px(6))
        self.back = ttk.Combobox(body, state="readonly", font=(FONT, 10), width=14)
        self.back.configure(values=("戻る時刻なし", *(name for name, _ in work_return.presets(self.home.board.now()))))
        self.back.current(0)
        self.back.grid(row=1, column=0, sticky="w", pady=(px(10), 0))
        self.close_button = button(body, "閉じる", self.close)
        self.close_button.grid(row=1, column=1, padx=px(8), pady=(px(10), 0))
        self.save_button = button(body, "保存", self.save, kind="primary", padx=px(18))
        self.save_button.grid(row=1, column=2, pady=(px(10), 0))
        self.info = label(body, "Enter で保存し、元の画面に戻ります。", fg=SOFT, size=9, wraplength=px(420))
        self.info.grid(row=2, column=0, columnspan=3, sticky="w", pady=(px(8), 0))
        win.bind("<Return>", lambda _: self.save())
        win.bind("<Escape>", lambda _: self.close())
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.update_idletasks()
        x = (win.winfo_screenwidth() - win.winfo_reqwidth()) // 2
        win.geometry(f"+{x}+{win.winfo_screenheight() // 4}")
        win.deiconify()
        self.focus()

    def focus(self):
        self.win.lift()
        bring_forward(self.win)
        self.win.grab_set()
        self.memo.focus_force()

    def save(self):
        text = self.memo.get()
        if self.state == "saved":
            self.close()
        if self.state != "typing":
            return
        if not text.strip():
            self._say("メモを一行入力してください。", ALERT)
            return
        board, preset = self.home.board, self.back.current() - 1
        self._enter("saving")
        self._say("保存しています…", SOFT)

        def write():
            """The saved job, its return time, and whether that time was left out although the job is saved."""
            # The same id on a retry finds the job already saved instead of adding a second one.
            task = board.create(text, task_id=self.intent)
            if preset < 0:
                return task, None, False
            try:
                at = work_return.presets(board.now())[preset][1]
                work_return.choose(board, task, at)
            except Exception:  # noqa: BLE001 - the job is saved, whatever stopped the time
                return task, None, True
            return task, at, False

        future = self.home.executor.submit(write)

        def finish():
            if not future.done():
                self.win.after(20, finish)
                return
            failed = future.exception()
            if failed:
                from .work_home import _error

                self._enter("typing")
                self._say("保存できませんでした。 " + _error(failed), ALERT)
                self.focus()
                return
            self._enter("saved")
            task, at, left_out = future.result()
            if at:
                self.home.expect_return(task, at)
            if left_out:
                # The job exists now. Saving again would add it twice, so stay open only to say this.
                self._say("作業は保存しました。戻る時刻だけ付けられませんでした。ホームで付け直せます。", ALERT)
                self.close_button.configure(state="normal")
                self.close_button.focus_set()
                return
            self._say("保存しました。", BRAND)
            self._hand_back()
            # Tk drops this timer with the window, so closing by hand first is safe.
            self.win.after(_CONFIRM_MS, self.close)

        self.win.after(10, finish)

    def _enter(self, state: Literal["typing", "saving", "saved"]):
        self.state = state
        for control in (self.memo, self.save_button, self.close_button):
            control.configure(state="normal" if state == "typing" else "disabled")
        self.back.configure(state="readonly" if state == "typing" else "disabled")

    def _say(self, text: str, color: str):
        self.info.configure(text=text, fg=color)

    def hold(self):
        """The home was asked to close while this note holds text that is not saved yet."""
        if self.state == "typing":
            self._say("保存するか、不要なら閉じてください。KaizenLog を終了すると、この入力は消えます。", ALERT)
        self.focus()

    def _hand_back(self):
        """Give the keyboard back to the app the user came from. Only once: they may have moved on."""
        window, self.window = self.window, 0
        return_to(window)

    def close(self):
        if self.state == "saving":
            return
        saved = self.state == "saved"
        self.link.typed = "" if saved else self.memo.get()
        self.link.quick = None
        self._hand_back()
        self.win.destroy()
        home = self.home
        if self.editor and self.editor.winfo_exists():
            self.editor.grab_set()
            if saved:
                # The list behind an editor is refreshed once that editor closes.
                self.editor.bind(
                    "<Destroy>", lambda e: e.widget is self.editor and home.root.after_idle(home._reload), add="+"
                )
        elif saved:
            home._reload(automatic=True)


class DesktopSettings:
    def __init__(self, link: DesktopLink):
        self.link = link
        root, choice = link.root, link.choice
        self.win = dialog(root, "呼び出し・通知", dots(root, 520))
        body = frame(self.win, padx=px(22), pady=px(18))
        body.grid(sticky="nsew")
        body.columnconfigure(0, weight=1)
        self.use_shortcut = tk.BooleanVar(self.win, bool(choice.shortcut))
        self.resident = tk.BooleanVar(self.win, choice.resident)
        line = frame(body)
        line.grid(row=0, sticky="ew")
        self.shortcut_box = toggle(line, "どの画面からでも、一行メモを開く", variable=self.use_shortcut)
        self.shortcut_box.pack(side="left")
        self.keys = ttk.Combobox(line, state="readonly", width=17, font=(FONT, 10), values=tuple(SHORTCUTS))
        self.keys.set(choice.shortcut or next(iter(SHORTCUTS)))
        self.keys.pack(side="right")
        self._explain(body, 1, "オンの間は、同じキーをほかのアプリでは使えません。")
        self.resident_box = toggle(body, "窓を閉じても、通知領域で待つ", variable=self.resident)
        self.resident_box.grid(row=2, sticky="w")
        self._explain(
            body, 3,
            "閉じた後も、一行メモと戻る時刻の通知を使えます。終了するには、通知領域のアイコンを右クリックします。"
            "Windowsの起動時に自動で始まることはありません。",
        )
        self._explain(
            body, 4,
            "戻る時刻の通知には作業名が表示されます。3桁以上の数字やパスなどを含む作業名は表示しません。"
            "画面を共有するときは、Windowsの応答不可も使えます。",
        )
        self.info = label(body, "", fg=ALERT, wraplength=px(470))
        self.info.grid(row=5, sticky="w")
        self.save_button = button(body, "この設定にする", self.save, kind="primary")
        self.save_button.grid(row=6, sticky="e", pady=(px(8), 0))
        self.shortcut_box.focus_set()

    @staticmethod
    def _explain(body, row, text):
        label(body, text, fg=SOFT, size=9, wraplength=px(450)).grid(
            row=row, sticky="w", padx=(px(20), 0), pady=(px(3), px(14))
        )

    def save(self):
        choice = Choice(self.keys.get() if self.use_shortcut.get() else "", self.resident.get())
        problem = self.link.change(choice)
        if problem:
            self.info.configure(text=problem)
            return
        self.win.destroy()
        self.link.home.feedback("呼び出しと通知の設定を保存しました。")
