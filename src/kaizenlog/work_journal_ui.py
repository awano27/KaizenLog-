"""Compare the two possible work-report updates before touching a daily note."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

from .work_journal import Choice, EntryPreview
from .work_ui import (
    ALERT,
    BASE,
    BRAND,
    FONT,
    INK,
    SOFT,
    button,
    dialog,
    dots,
    frame,
    label,
    px,
    toggle,
)


def _reader(parent, row: int) -> tk.Text:
    box = frame(parent)
    box.grid(row=row, column=0, sticky="nsew")
    parent.rowconfigure(row, weight=1)
    text = tk.Text(
        box, font=(FONT, 10), bg=BASE, fg=INK, relief="flat", wrap="char",
        height=5, width=48, padx=px(10), pady=px(5), spacing3=px(2), takefocus=True,
    )
    bar = ttk.Scrollbar(box, command=text.yview)
    text.configure(yscrollcommand=bar.set)
    bar.pack(side="right", fill="y")
    text.pack(fill="both", expand=True)
    text.bind("<Tab>", lambda _: text.tk_focusNext().focus_set() or "break")
    text.bind("<Shift-Tab>", lambda _: text.tk_focusPrev().focus_set() or "break")
    return text


class JournalReview:
    """A second modal above the draft. Going back leaves both the draft and file intact."""

    def __init__(
        self, parent: tk.Toplevel, preview: EntryPreview, finish: Callable[[Choice | None], None]
    ):
        self.preview, self.parent, self.finish = preview, parent, finish
        self.win = dialog(parent, "日誌の更新を確認", dots(parent, 670))
        self.win.bind("<Escape>", lambda _: self.close(None))
        self.win.protocol("WM_DELETE_WINDOW", lambda: self.close(None))
        self.win.rowconfigure(0, weight=1)
        body = frame(self.win, padx=px(18), pady=px(14))
        body.grid(sticky="nsew")
        body.columnconfigure(0, weight=1)
        removed, added = preview.removed, preview.added
        title = (
            f"置き換えると、前回から消える文が{len(removed)}行あります。"
            if removed else "今回の下書きに、前回の文はすべて残っています。"
        )
        label(body, title, size=12, bold=True, fg=ALERT if removed else INK, wraplength=px(620)).grid(
            row=0, sticky="w", pady=(0, px(6))
        )
        self.changes = _reader(body, 1)
        self.changes.tag_configure("remove", foreground=ALERT)
        self.changes.tag_configure("add", foreground=BRAND)
        self.changes.tag_configure("title", font=(FONT, 10, "bold"), spacing1=px(5))
        for lines, prefix, tag in ((removed, "－", "remove"), (added, "＋", "add")):
            for line in lines:
                self.changes.insert("end", f"{prefix} {line or '（空行）'}\n", tag)
        if not removed and not added:
            self.changes.insert("end", "追加・削除された行はありません。\n")
        for title, text in (
            ("前回の日誌", preview.previous),
            ("今回の自動生成文", preview.generated),
            ("今回の下書き", preview.text if preview.generated != preview.text else "自動生成文と同じです。"),
        ):
            self.changes.insert("end", f"【{title}】\n", "title")
            self.changes.insert("end", f"{text}\n")
        self.changes.configure(state="disabled")

        can_keep = bool(preview.kept.strip())
        hint = "追記を残すと、前回の訂正や削除も反映します。本文をご確認ください。"
        if preview.legacy:
            hint = "旧形式のため追記を区別できません。「追記を残して更新」では前回の全文を残します。"
        elif not can_keep:
            hint = "前回の削除を反映すると空欄になります。戻って下書きに文を足すか、置き換えてください。"
        label(body, hint, fg=SOFT, wraplength=px(620)).grid(row=2, sticky="w", pady=(px(10), px(2)))
        choices = frame(body)
        choices.grid(row=3, sticky="ew", pady=(0, px(6)))
        self.mode = tk.StringVar(self.win, "keep" if can_keep and not preview.legacy else "")
        for key, name in (("keep", "追記を残して更新"), ("replace", "今回の内容で置き換える")):
            option = toggle(
                choices, name, variable=self.mode, value=key, command=self.refresh, bold=True, padding=px(2)
            )
            option.pack(side="left", padx=(0, px(12)))
            setattr(self, key, option)
        if not can_keep:
            self.keep.configure(state="disabled")
        self.heading = label(body, bold=True, wraplength=px(620))
        self.heading.grid(row=4, sticky="w", pady=(0, px(4)))
        self.result = _reader(body, 5)
        label(body, str(preview.path), size=9, fg=SOFT, wraplength=px(620)).grid(
            row=6, sticky="w", pady=(px(6), px(8))
        )
        actions = frame(body)
        actions.grid(row=7, sticky="ew")
        self.back = button(actions, "戻る", lambda: self.close(None))
        self.back.pack(side="left")
        self.apply = button(actions, "日誌に反映", lambda: self.close(self.mode.get()), kind="primary")
        self.apply.pack(side="right")
        for item in (self.back, self.apply, self.keep, self.replace):
            item.bind("<Return>", lambda e: e.widget.invoke() or "break")
        self.refresh()
        (self.apply if self.mode.get() else self.back).focus_set()

    def refresh(self):
        mode = self.mode.get()
        value = self.preview.kept if mode == "keep" else self.preview.text
        removed = self.preview.removed_if_kept if mode == "keep" else self.preview.removed
        summary = f"前回から{len(removed)}行削除" if removed else "削除なし"
        self.heading.configure(
            text=f"日誌に残る本文　{self.preview.day}「作業の確認結果」" + (f"　{summary}" if mode else ""),
            fg=ALERT if mode and removed else INK,
        )
        self.result.configure(state="normal")
        self.result.delete("1.0", "end")
        self.result.insert("1.0", value if mode else "上の更新方法を選ぶと、反映する本文が表示されます。")
        self.result.yview_moveto(0)
        self.result.configure(state="disabled")
        self.apply.configure(state="normal" if mode else "disabled")

    def close(self, choice: Choice | None):
        self.win.destroy()
        if self.parent.winfo_exists():
            self.parent.grab_set()
            self.finish(choice)
