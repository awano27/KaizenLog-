"""One optional picker for check examples and reusable questions."""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from .work_suggestions import (
    PROJECT,
    TEMPLATES,
    _safe_label,
    add_examples,
    add_suggestions,
    choices,
    manage,
    remember,
)
from .work_ui import (
    ALERT,
    BASE,
    BRAND,
    FONT,
    INK,
    MINT,
    PAPER,
    SOFT,
    Scroller,
    button,
    dialog,
    entry,
    frame,
    label,
    lock_editor,
    scroll_under_pointer,
)
from .workspace import check_key


def show_suggestions(home, task):
    board = home.board

    def show(items, problem=""):
        if home.board is board and home.selected == task:
            home.suggestions = _Picker(home, task, items)
            if problem:
                home.suggestions.notice(problem, error=True)

    home._run(
        lambda: choices(board, task, manage=True),
        show,
        failure=lambda reason: show((), reason),
        waiting="この案件の確認候補を調べています…",
    )


class _Picker:
    def __init__(self, home, task, items):
        self.home, self.board, self.task = home, home.board, task
        self.items = items
        self.changed = False
        self.example_choices = {}
        self.past_choices = {}
        self.source_index = -1
        self.text = tk.StringVar(home.root)
        self.scopes = ([PROJECT] if task.project else []) + list(TEMPLATES)
        self.scope = PROJECT if task.project else None

        scale = home.root.winfo_fpixels("1i") / 96
        width = min(int(610 * scale), home.root.winfo_screenwidth() - 50)
        self.win = win = dialog(home.root, "確認例・候補", width)
        win.rowconfigure(0, weight=1)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", self.close)
        win.bind("<Control-Return>", lambda e: self.apply.invoke() if self.apply.winfo_ismapped() else None)
        win.bind("<MouseWheel>", scroll_under_pointer)
        body = frame(win, padx=18, pady=14)
        body.grid(row=0, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(3, weight=1)
        label(body, task.title, size=13, bold=True, width=1).grid(row=0, sticky="ew")
        row = frame(body)
        row.grid(row=1, sticky="ew", pady=(10, 8))
        self.tabs = {}
        for i, (key, title) in enumerate(
            (
                ("examples", "確認例"),
                ("past", "前回の候補"),
                ("remember", "次回に残す"),
                ("manage", "候補の管理"),
            )
        ):
            row.columnconfigure(i, weight=1, uniform="tabs")
            tab = button(row, title, lambda k=key: self.render(k), padx=4)
            tab.grid(row=0, column=i, sticky="ew", padx=(0, 3))
            self.tabs[key] = tab

        self.scope_row = frame(body)
        self.scope_row.grid(row=2, sticky="ew", pady=(3, 6))
        label(self.scope_row, "対象", bold=True).pack(side="left", padx=(0, 12))
        self.scope_picker = ttk.Combobox(
            self.scope_row,
            font=(FONT, 10),
            width=1,
            state="readonly",
            values=tuple(
                f"この案件　{task.project}" if s == PROJECT else f"作業種別　{s}" for s in self.scopes
            ),
        )
        self.scope_picker.pack(side="left", fill="x", expand=True)
        self.scope_picker.bind("<<ComboboxSelected>>", self._pick_scope)
        if self.scope:
            self.scope_picker.current(0)
        else:
            self.scope_picker.set("作業種別を選んでください")

        self.wrap = width - 82
        self.scroll = Scroller(body)
        self.scroll.grid(row=3, sticky="nsew")
        height = min(int(340 * scale), win.winfo_screenheight() - int(245 * scale) - 95)
        self.scroll.canvas.configure(height=max(125, height))
        self.hint = label(body, fg=SOFT, wraplength=width - 50)
        self.hint.grid(row=4, sticky="ew", pady=(6, 10))
        foot = frame(body)
        foot.grid(row=5, sticky="ew")
        self.close_button = button(foot, "閉じる", self.close)
        self.close_button.pack(side="left")
        self.apply = button(foot, "", self._apply, kind="primary")
        self.render("past" if any(s.available(task) for s in items) else "examples")
        home.feedback("選んだ項目だけを未確認として追加できます。")

    def close(self, event=None):
        if getattr(self.win, "_saving", False):
            return
        self.win.destroy()
        if self.changed:
            self.home.refresh(self.task.id, "確認候補の設定を更新しました。")

    def notice(self, text, *, error=False):
        self.hint.configure(text=text, fg=ALERT if error else SOFT)

    def render(self, page):
        self.page = page
        self.scroll.reset()
        self.buttons = {}
        for key, tab in self.tabs.items():
            active = key == page
            tab.configure(
                bg=BRAND if active else BASE,
                fg=PAPER if active else INK,
                relief="sunken" if active else "flat",
            )
        self.apply.pack_forget()
        if page == "examples":
            self.scope_row.grid_remove()
            self._examples()
        else:
            self.scope_row.grid()
            if page == "remember":
                self._register()
            else:
                self._list(page == "manage")

    def _examples(self):
        self.example_boxes = {}
        current = {check_key(c.label) for c in self.task.checks}
        for name, examples in TEMPLATES.items():
            label(self.scroll.body, name, bold=True, fg=BRAND).pack(anchor="w", pady=(9, 2))
            for text in examples:
                if text not in self.example_choices:
                    self.example_choices[text] = tk.BooleanVar(self.win)
                exists = check_key(text) in current
                box = tk.Checkbutton(
                    self.scroll.body,
                    text=text + ("　追加済み" if exists else ""),
                    state="disabled" if exists else "normal",
                    anchor="w",
                    font=(FONT, 11),
                    variable=self.example_choices[text],
                    bg=PAPER,
                    fg=INK,
                    activebackground=MINT,
                    command=self._check_selection,
                    takefocus=not exists,
                )
                self.scroll.watch(box).pack(fill="x", pady=1)
                self.example_boxes[text] = box
        self.notice("必要な項目だけを選んでください。すべて未確認から始まります。")
        self.apply.pack(side="right")
        self._check_selection()

    def _check_selection(self):
        choices = self.example_choices if self.page == "examples" else self.past_choices
        count = sum(c.get() for c in choices.values())
        if self.page == "past":
            for item, checked in choices.items():
                # A one-click action must not silently discard the rest of a selection.
                self.buttons[item.label, "add"].configure(state="disabled" if count else "normal")
                for action in ("skip", "pause"):
                    self.buttons[item.label, action].configure(
                        state="disabled" if checked.get() else "normal"
                    )
        self.apply.configure(
            text=f"選んだ{count}件を追加" if count else "選んだ項目を追加",
            state="normal" if count else "disabled",
        )

    def _register(self):
        body = self.scroll.body
        if not self.task.checks:
            label(body, "まだ確認項目がありません。", bold=True).pack(anchor="w", pady=(20, 8))
            self.notice("先に「確認例」か、作業画面の「項目を追加」から確認項目を追加してください。")
            return
        label(body, "今回の確認項目", bold=True).pack(anchor="w", pady=(12, 5))
        picker = self.source_picker = ttk.Combobox(
            body,
            font=(FONT, 11),
            state="readonly",
            width=1,
            values=tuple(c.label for c in self.task.checks),
        )
        self.scroll.watch(picker).pack(fill="x")
        picker.bind("<<ComboboxSelected>>", self._pick_source)
        if self.source_index < 0:
            picker.set("確認項目を選んでください")
        else:
            picker.current(self.source_index)
        label(body, "次回の確認文", bold=True).pack(anchor="w", pady=(18, 5))
        self.question = entry(body, textvariable=self.text)
        self.scroll.watch(self.question).pack(fill="x")
        label(
            body,
            "例　先頭ゼロが残るか\n人名・会社名・ファイル名・数字を省いて、ほかの仕事にも使える文にしてください。",
            fg=SOFT,
            wraplength=self.wrap,
        ).pack(anchor="w", pady=8)
        self.apply.configure(text="確認文だけを登録", state="normal")
        self.apply.pack(side="right")
        if self.scope == PROJECT:
            self.notice("この案件の別の作業で使えます。結果や観測値は引き継ぎません。")
        elif self.scope:
            self.notice("この作業種別を選ぶと、別の案件にもこの確認文が表示されます。")
        else:
            self.notice("対象の作業種別を選んでください。同じ種別を選んだ別の案件にも表示されます。")

    def _pick_source(self, event):
        self.source_index = self.source_picker.current()
        try:
            self.text.set(_safe_label(self.board, self.task, self.task.checks[self.source_index].label))
        except ValueError as exc:
            self.text.set("")
            self.notice(str(exc), error=True)
        self.question.focus_set()

    def _apply(self):
        board, task = self.board, self.task
        if self.page == "examples":
            selected = tuple(s for s, flag in self.example_choices.items() if flag.get())
            self.home.change(
                lambda: add_examples(board, task, selected),
                "選んだ確認例を未確認で追加しました。",
                win=self.win,
            )
        elif self.page == "past":
            selected = tuple(item for item, flag in self.past_choices.items() if flag.get())
            if selected:
                self._accept(selected)
        elif self.page == "remember":
            if self.source_index < 0 or not self.scope or not self.text.get().strip():
                self.notice("対象と今回の確認項目を選び、次回の確認文を入力してください。", error=True)
                return
            source, scope, text = task.checks[self.source_index], self.scope, self.text.get()

            def register():
                remember(board, task, source.id, scope, text)
                return task

            self.home.change(
                register, "次回の候補に登録しました。「確認例・候補」で管理できます。", win=self.win
            )

    def _list(self, managing):
        items = [s for s in self.items if managing or s.available(self.task)]
        self.past_boxes = {}
        if not managing:
            # Preserve other choices across a skip, never across a scope or revision change.
            self.past_choices = {item: flag for item, flag in self.past_choices.items() if item in items}
        multi = not managing and (len(items) > 1 or any(c.get() for c in self.past_choices.values()))
        if not items:
            text = "この対象に登録した候補はありません。" if managing else "今追加できる候補はありません。"
            if self.scope is None:
                text = "上で作業種別を選ぶと、その種別の候補が表示されます。"
            label(self.scroll.body, text, bold=True, wraplength=self.wrap).pack(anchor="w", pady=(20, 8))
            label(
                self.scroll.body,
                "「次回に残す」から、今回の確認項目を別の作業で使えます。",
                fg=SOFT,
                wraplength=self.wrap,
            ).pack(anchor="w")
        for item in items:
            row = frame(self.scroll.body, pady=7)
            row.pack(fill="x")
            if multi:
                if item not in self.past_choices:
                    self.past_choices[item] = tk.BooleanVar(self.win)
                box = tk.Checkbutton(
                    row,
                    text=item.label,
                    variable=self.past_choices[item],
                    command=self._check_selection,
                    anchor="w",
                    justify="left",
                    wraplength=self.wrap - 24,
                    bg=PAPER,
                    fg=INK,
                    activebackground=MINT,
                    font=(FONT, 10, "bold"),
                )
                self.scroll.watch(box, row).pack(anchor="w", pady=(0, 4))
                self.past_boxes[item.label] = box
            else:
                label(row, item.label, bold=True, wraplength=self.wrap).pack(anchor="w", pady=(0, 4))
            actions = frame(row)
            actions.pack(anchor="w")
            if managing:
                if item.skipped:
                    self._action(actions, item, "unskip", "今回の非表示を戻す")
                if item.paused:
                    self._action(actions, item, "resume", "休止を解除", "primary")
                else:
                    self._action(actions, item, "pause", "休止")
                self._action(actions, item, "remove", "登録を解除…", "warn")
            else:
                self._action(actions, item, "add", "追加", "primary")
                self._action(actions, item, "skip", "今回は不要")
                self._action(actions, item, "pause", "今後は表示しない", "quiet")
        if managing:
            self.notice(
                "休止すると、選んだ対象の全作業で非表示になります。登録を解除しても追加済みの項目は残ります。"
            )
        else:
            hint = (
                "「今回は不要」はこの作業だけ、「今後は表示しない」は対象全体です。「候補の管理」で戻せます。"
            )
            if multi:
                self.apply.pack(side="right")
                self._check_selection()
                hint = "チェックした候補をまとめて追加できます。\n" + hint
            self.notice(hint)

    def _action(self, row, item, action, title, kind="plain"):
        control = button(row, title, lambda: self._act(item, action), kind=kind, padx=9, pady=3)
        self.scroll.watch(control, row.master).pack(side="left", padx=(0, 5))
        self.buttons[item.label, action] = control

    def _accept(self, selected):
        board, task = self.board, self.task
        self.home.change(
            lambda: add_suggestions(board, task, selected), "候補を未確認で追加しました。", win=self.win
        )

    def _act(self, item, action):
        board, task = self.board, self.task
        if action == "add":
            self._accept((item,))
            return
        if action == "remove" and not messagebox.askyesno(
            "候補の登録を解除",
            f"「{item.label}」を候補から削除しますか？\n追加済みの確認と記録は残ります。",
            parent=self.win,
            default="no",
        ):
            return
        self._reload(lambda: manage(board, task, item, action))

    def _pick_scope(self, event):
        self.scope = self.scopes[self.scope_picker.current()]
        self.items = ()
        self.past_choices = {}
        self.render(self.page)
        self._reload()

    def _reload(self, operation=None):
        board, task, scope = self.board, self.task, self.scope
        if self.home.busy or self.home._prompting:
            self.notice("処理中です。終わってからもう一度お試しください。", error=True)
            return
        position = self.scroll.canvas.yview()[0]
        restore = lock_editor(self.win)
        if not operation:
            self.win.title("確認例・候補　読み込み中…")

        def failed(reason):
            restore()
            self.notice(reason, error=True)

        def loaded(items):
            restore()
            self.items = items
            self.render(self.page)
            if operation and position:
                self.win.after_idle(self.scroll.canvas.yview_moveto, position)
            self.home.feedback("候補の設定を更新しました。" if operation else "対象を切り替えました。")

        def read():
            self.home._run(
                lambda: choices(board, task, scope, manage=True),
                loaded,
                failure=failed,
                waiting="確認候補を調べています…",
            )

        def saved(_):
            self.changed = True
            read()

        if operation:
            self.home._run(operation, saved, failure=failed)
        else:
            read()
