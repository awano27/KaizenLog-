"""Editors for one check and four local drafts. No model or clipboard access on open."""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING

from . import work_sample
from .work_drafts import Drafts, check_sources
from .work_journal import preview_entry, save_entry
from .work_ui import (
    ALERT,
    BASE,
    BRAND,
    FONT,
    INK,
    LINE,
    MINT,
    PAPER,
    SOFT,
    button,
    dialog,
    entry,
    frame,
    label,
)
from .workspace import VERDICTS, Check, Task

if TYPE_CHECKING:
    from .work_home import WorkHome


class CheckEditor:
    def __init__(self, home: WorkHome, task: Task, check: Check):
        self.home, self.task, self.check = home, task, check
        self.win = dialog(home.root, "確認結果を記録", 610)
        form = frame(self.win, padx=22, pady=18)
        form.grid(sticky="nsew")
        form.columnconfigure(1, weight=1)
        label(form, check.label, bold=True, size=15, wraplength=550).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 12)
        )
        self.state = tk.StringVar(self.win, check.state)
        self.share = tk.BooleanVar(self.win, check.share)
        self.radios = {}
        label(form, "本人の判定", bold=True).grid(row=1, column=0, sticky="w")
        choices = frame(form, BASE, padx=4, pady=5)
        choices.grid(row=1, column=1, sticky="ew")
        for key, name in VERDICTS.items():
            choice = tk.Radiobutton(
                choices,
                text=name,
                variable=self.state,
                value=key,
                command=self._state_changed,
                bg=BASE,
                activebackground=BASE,
                fg=ALERT if key == "investigate" else INK,
                font=(FONT, 11, "bold"),
                padx=8,
            )
            choice.pack(side="left")
            self.radios[key] = choice
        self._original_state = check.state
        self.extra = []
        for i, (key, title) in enumerate(
            (
                ("observed", "観測メモ（手元のみ）"),
                ("result", "確認結果"),
                ("request", "AIに頼みたいこと"),
                ("follow_up", "次の自分へ"),
            ),
            2,
        ):
            caption = label(form, title)
            caption.grid(row=i, column=0, sticky="w", padx=(0, 12))
            field = entry(form, getattr(check, key), width=42)
            field.grid(row=i, column=1, sticky="ew", ipady=4, pady=6)
            setattr(self, key, field)
            if key in ("request", "follow_up"):
                self.extra.extend((caption, field))
        self.share_box = tk.Checkbutton(
            form,
            text="確認結果とAIに頼みたいことを共有用の下書きに使う",
            variable=self.share,
            font=(FONT, 10),
            bg=PAPER,
            activebackground=PAPER,
            fg=INK,
        )
        self.share_box.grid(row=6, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self.explanation = label(form, "", size=10, fg=SOFT, wraplength=550)
        self.explanation.grid(row=7, column=0, columnspan=2, sticky="w", pady=(4, 10))
        if home.sample and home.example_id == check.id:
            example = frame(form, MINT, padx=10, pady=7)
            example.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(6, 12))
            label(example, "架空の表示例　00127 → 127", fg=BRAND, bold=True).pack(side="left")
            self.example_button = button(example, "この例を入力", self.fill_example, kind="outline")
            self.example_button.pack(side="right")
        actions = frame(form)
        actions.grid(row=9, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        button(actions, "項目を外す", self.remove, kind="quiet").pack(side="left")
        self.save_button = button(actions, "結果を保存", self.save, kind="primary")
        self.save_button.pack(side="right")
        button(actions, "キャンセル", self.win.destroy).pack(side="right", padx=8)
        self.win.bind("<Control-Return>", lambda e: self.save())
        self._state_changed()
        self.radios["confirmed" if check.state == "pending" else check.state].focus_set()

    def _state_changed(self):
        state = self.state.get()
        self.result.configure(state="normal")
        if state != self._original_state and self._original_state != "pending":
            # Never present an old problem statement as the wording for a new success.
            for field, old in ((self.observed, self.check.observed), (self.result, self.check.result)):
                if field.get() == old:
                    field.delete(0, "end")
            self.share.set(False)
        if state == "pending":
            self.share.set(False)
            self.result.configure(state="disabled")
        self.share_box.configure(state="disabled" if state == "pending" else "normal")
        self.save_button.configure(
            text=(
                "結果を保存"
                if state != "pending"
                else "判定を取り消す"
                if self.check.checked_at
                else "メモを保存"
            )
        )
        for widget in self.extra:
            if state == "investigate":
                widget.grid()
            else:
                widget.grid_remove()
        self.explanation.configure(
            fg=SOFT,
            text=(
                "未確認に戻すと、直前の結果は履歴だけに残ります。"
                if state == "pending" and self.check.checked_at
                else "まだ判断できないときは、観測メモだけを残せます。日報や依頼には載りません。"
                if state == "pending"
                else "各欄は任意です。チェックを外すと日報と依頼には判定の件数だけを使います。\n"
                "実際の値や個人情報は観測メモに残し、共有用の欄には書かないでください。"
            ),
        )

    def fill_example(self):
        self.state.set("investigate")
        self._state_changed()
        for field, text in (
            (self.observed, work_sample.OBSERVED),
            (self.result, work_sample.RESULT),
            (self.request, work_sample.REQUEST),
            (self.follow_up, work_sample.FOLLOW_UP),
        ):
            field.delete(0, "end")
            field.insert(0, text)
        self.share.set(True)

    def remove(self):
        if messagebox.askyesno(
            "項目を外す",
            "この項目と結果を現在の一覧・下書きから外しますか？\n以前の状態は履歴に残ります。",
            parent=self.win,
        ):
            self.home.change(
                lambda: self.home.board.remove_check(self.task, self.check.id),
                "確認項目を外しました。",
                win=self.win,
            )

    def save(self):
        state = self.state.get()
        if state == self.check.state == "pending" and not (
            self.observed.get().strip() or self.check.observed
        ):
            self.explanation.configure(text="観測メモを入力するか、本人の判定を選んでください。", fg=ALERT)
            return
        values = {
            "observed": self.observed.get(),
            "result": self.result.get(),
            "share": self.share.get(),
            "request": self.request.get(),
            "follow_up": self.follow_up.get(),
        }
        feedback = (
            "観測メモを保存しました。判定は未確認のままです。"
            if state == self.check.state == "pending"
            else f"「{VERDICTS[state]}」を保存しました。下書きに反映しました。"
        )
        self.home.change(
            lambda: self.home.board.review(self.task, self.check.id, state, **values), feedback, win=self.win
        )


DRAFT_NAMES = {
    "daily": "日報",
    "request": "AIへの追加依頼",
    "handoff": "次の自分へ",
    "history": "案件別の履歴",
}


class DraftEditor:
    def __init__(self, home: WorkHome, task: Task, drafts: Drafts, tab: str):
        self.home, self.board, self.task, self.drafts = home, home.board, task, drafts
        self.win = dialog(home.root, "下書きを編集", 690)
        self.win.rowconfigure(0, weight=1)
        body = frame(self.win, padx=20, pady=18)
        body.grid(sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(2, weight=1)
        bar = frame(body)
        bar.grid(row=0, column=0, sticky="ew")
        self.tabs = {
            key: button(bar, name, lambda k=key: self.switch(k)) for key, name in DRAFT_NAMES.items()
        }
        for item in self.tabs.values():
            item.pack(side="left", padx=(0, 6))
        self.scope = label(body, "", bold=True, wraplength=620)
        self.scope.grid(row=1, column=0, sticky="w", pady=(14, 8))
        paper = frame(body, LINE, padx=1, pady=1)
        paper.grid(row=2, column=0, sticky="nsew")
        self.text = tk.Text(
            paper,
            font=(FONT, 12),
            fg=INK,
            bg=PAPER,
            padx=12,
            pady=12,
            wrap="char",
            undo=True,
            height=10,
            width=61,
            relief="flat",
            spacing3=5,
        )
        scroll = ttk.Scrollbar(paper, command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.text.pack(fill="both", expand=True)
        self.info = label(body, "", fg=SOFT, wraplength=625)
        self.info.grid(row=3, column=0, sticky="w", pady=(10, 6))
        actions = frame(body)
        actions.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        button(actions, "閉じる", self.win.destroy).pack(side="left")
        self.copy_button = button(actions, "コピー", self.copy, kind="primary", padx=20)
        self.copy_button.pack(side="right")
        self.note_button = button(actions, "日誌に反映…", self.save_note)
        self.active = None
        self.edits = {key: getattr(drafts, key) for key in DRAFT_NAMES}
        self.switch(tab)
        self.tabs[tab].focus_set()
        self.text.bind("<Tab>", lambda e: self._leave_text(forward=True))
        self.text.bind("<Shift-Tab>", lambda e: self._leave_text(forward=False))
        self.win.bind("<Control-Shift-C>", lambda event: self.copy())

    def _leave_text(self, *, forward):
        target = self.text.tk_focusNext() if forward else self.text.tk_focusPrev()
        target.focus_set()
        return "break"

    def value(self) -> str:
        return self.text.get("1.0", "end-1c")

    def switch(self, key):
        if self.active:
            self.edits[self.active] = self.value()
        self.active = key
        for name, item in self.tabs.items():
            item.configure(bg=BRAND if key == name else BASE, fg=PAPER if key == name else INK)
        scope = {
            "daily": f"{self.drafts.source.day}　全作業の確認結果",
            "request": f"依頼の対象　{self.task.title}",
            "handoff": f"作業の続き　{self.task.title}",
            "history": f"案件　{self.task.project or '未指定のため、この作業のみ'}",
        }
        self.scope.configure(text=scope[key])
        self.text.delete("1.0", "end")
        self.text.insert("1.0", self.edits[key])
        self.text.edit_reset()
        self.note_button.pack_forget()
        if key == "daily":
            self.note_button.pack(side="right", padx=10)
        privacy = (
            "共有前に内容をご確認ください。ここから外部に送信されることはありません。"
            if key in ("daily", "request")
            else "自分用です。作業名や手元のメモが含まれるため、共有にはご注意ください。"
        )
        self.info.configure(text=privacy + "\n編集はこの画面を閉じるまで保持します。", fg=SOFT)

    def status(self, text, error=False):
        if self.win.winfo_exists():
            self.info.configure(text=text, fg=ALERT if error else BRAND)
        self.home.feedback(text, error=error)

    def copy(self):
        key, value = self.active, self.value()

        def verified(_):
            if not self.win.winfo_exists() or self.active != key or self.value() != value:
                self.home.feedback("文章が変わったため、コピーを中止しました。", error=True)
                return
            try:
                self.win.clipboard_clear()
                self.win.clipboard_append(value)
            except tk.TclError:
                self.status("コピーできませんでした。本文を選択してコピーしてください。", True)
                return
            self.status("編集した本文をクリップボードにコピーしました。")

        self.home._run(
            lambda: check_sources(self.board, self.drafts),
            verified,
            failure=lambda msg: self.status(msg, True),
            waiting="確認結果を照合しています…",
        )

    def save_note(self):
        if self.active != "daily":
            return
        value = self.value()

        def confirm(preview):
            if not self.win.winfo_exists() or self.active != "daily" or self.value() != value:
                self.home.feedback("日報が変わったため、日誌への反映を中止しました。", error=True)
                return
            if not messagebox.askyesno(
                "日誌に反映",
                f"{preview.day} の「作業の確認結果」欄をこの日報で更新します。"
                f"\n手書きの本文と既存の日報欄は保ちます。\n\n{preview.path}",
                parent=self.win,
            ):
                self.status("日誌への反映を取り消しました。")
                return

            def write():
                with self.board.export_lock():
                    check_sources(self.board, self.drafts)
                    return save_entry(self.board.cfg, preview)

            self.home._run(
                write,
                lambda path: self.status(f"日誌に反映しました。{path.name}"),
                failure=lambda msg: self.status(msg, True),
            )

        self.home._run(
            lambda: preview_entry(self.board.cfg, self.drafts.source.day, value),
            confirm,
            failure=lambda msg: self.status(msg, True),
            waiting="日誌の保存先を確認しています…",
        )
