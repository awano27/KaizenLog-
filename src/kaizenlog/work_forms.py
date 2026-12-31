"""Editors for one check and four local drafts. No model or clipboard access on open."""

from __future__ import annotations

import sqlite3
import tkinter as tk
from datetime import timedelta
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING

from . import work_return, work_sample
from .privacy import PrivacyError
from .work_drafts import Drafts, _cleaner, check_sources, masking_reason, shared_lines
from .work_journal import EntryPreview, preview_entry, save_entry
from .work_journal_ui import JournalReview
from .work_report import remember, revise
from .work_steps import use_steps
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
    Scroller,
    button,
    dialog,
    dots,
    entry,
    frame,
    label,
    lock_editor,
    px,
    scroll_under_pointer,
    toggle,
)
from .workspace import VERDICTS, Check, Task

if TYPE_CHECKING:
    from .work_home import WorkHome


class CheckEditor:
    """A correction keeps its date. A new check never inherits sharing consent."""

    def __init__(self, home: WorkHome, task: Task, check: Check | None, *, recheck=False):
        self.home, self.task, self.recheck = home, task, recheck
        self.check_id = check.id if check else None
        self.check = check = check or Check("", task.title)
        self.correcting = bool(check.checked_at) and not recheck
        title = "今日、再確認した結果" if recheck else "記録を訂正" if self.correcting else "確認結果を記録"
        width = min(dots(home.root, 620), home.root.winfo_screenwidth() - dots(home.root, 50))
        self.win = dialog(home.root, title, width)
        self.win.rowconfigure(0, weight=1)
        self.scroll = Scroller(self.win)
        self.scroll.grid(row=0, column=0, sticky="nsew")
        self.scroll.canvas.configure(width=width)
        form = frame(self.scroll.body, padx=px(20), pady=px(12))
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        wrap = width - dots(home.root, 68)
        label(form, check.label, bold=True, size=14, wraplength=wrap).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, px(6))
        )
        if check.checked_at:
            day = check.checked_at[:10]
            caption = (
                f"前回は {day}。同じ判定でも、今日の確認として記録します。"
                if recheck
                else f"{day} の記録を直します。確認日は変わりません。"
            )
            label(form, caption, fg=SOFT, wraplength=wrap).grid(row=1, columnspan=2, sticky="w", pady=(0, px(8)))
        self.state = tk.StringVar(self.win, check.state)
        self.share = tk.BooleanVar(self.win, check.share and not recheck)
        self._last_state = check.state
        self._results = {check.state: check.result}
        self._old_observation = ""
        self._offered = ""
        self.radios = {}
        label(form, "本人の判定", bold=True).grid(row=2, column=0, sticky="w")
        choices = frame(form, BASE, padx=px(4), pady=px(4))
        choices.grid(row=2, column=1, sticky="ew")
        for key, name in VERDICTS.items():
            choice = toggle(
                choices,
                name,
                variable=self.state,
                value=key,
                state="disabled" if recheck and key == "pending" else "normal",
                command=self._state_changed,
                fg=ALERT if key == "investigate" else INK,
                size=11,
                bold=True,
                padding=px(6),
            )
            choice.pack(side="left")
            self.radios[key] = choice
            self.scroll.watch(choice)
        self._fields = {}
        self._values = {}
        for row, key, name in (
            (3, "observed", "自分用の観測"),
            (4, "follow_up", "次の自分へ"),
            (6, "result", "共有してよい確認結果"),
            (7, "request", "AIに頼みたいこと"),
        ):
            caption = label(form, name)
            caption.grid(row=row, column=0, sticky="w", padx=(0, px(12)))
            initial = "" if recheck and key == "observed" else getattr(check, key)
            value = self._values[key] = tk.StringVar(self.win, initial)
            field = entry(form, width=16, textvariable=value)
            field.grid(row=row, column=1, sticky="ew", ipady=px(4), pady=px(4))
            self._fields[key] = (caption, field)
            setattr(self, key, field)
            self.scroll.watch(field)
        # Keep the input column in place when optional sharing fields appear.
        form.columnconfigure(0, minsize=self._fields["result"][0].winfo_reqwidth() + dots(form, 12))
        self.share_box = toggle(
            form, "日報とAIへの追加依頼に共有文を使う", variable=self.share, command=self._share_changed, bold=True
        )
        self.share_box.grid(row=5, column=0, columnspan=2, sticky="w", pady=(px(5), px(2)))
        self.share_box.lift(self.follow_up)  # Tab goes from consent to the newly visible result.
        self.scroll.watch(self.share_box)
        self.explanation = label(form, "", fg=SOFT, wraplength=wrap)
        self.explanation.grid(row=8, column=0, columnspan=2, sticky="w", pady=(px(4), px(6)))
        self._paper = frame(form, BASE)
        self._paper.grid(row=9, column=0, columnspan=2, sticky="ew")
        self.preview = tk.Text(
            self._paper,
            font=(FONT, 10),
            fg=INK,
            bg=BASE,
            relief="flat",
            wrap="char",
            height=4,
            width=30,
            padx=px(10),
            pady=px(6),
            takefocus=True,
        )
        bar = ttk.Scrollbar(self._paper, command=self.preview.yview)
        self.preview.configure(yscrollcommand=bar.set)
        self.preview.tag_configure("heading", foreground=BRAND, font=(FONT, 10, "bold"))
        bar.pack(side="right", fill="y")
        self.preview.pack(fill="both", expand=True)
        self.preview.bind("<Tab>", lambda _: self.preview.tk_focusNext().focus_set() or "break")
        self.preview.bind("<Shift-Tab>", lambda _: self.preview.tk_focusPrev().focus_set() or "break")
        self.scroll.watch(self.preview)
        if home.sample and check.id and home.example_id == check.id and check.state == "pending":
            example = frame(form, MINT, padx=px(10), pady=px(5))
            example.grid(row=10, column=0, columnspan=2, sticky="ew", pady=(px(6), 0))
            label(example, "架空の表示例　00127 → 127", fg=BRAND, bold=True).pack(side="left")
            self.example_button = button(example, "この例を入力", self.fill_example, kind="outline")
            self.example_button.pack(side="right")
            self.scroll.watch(self.example_button)
        actions = frame(self.win, padx=px(20), pady=px(10))
        actions.grid(row=1, column=0, sticky="ew")
        if self.check_id and not recheck:
            button(actions, "項目を外す", self.remove, kind="quiet").pack(side="left")
        self.save_button = button(actions, "結果を保存", self.save, kind="primary")
        self.save_button.pack(side="right")
        button(actions, "キャンセル", self.win.destroy).pack(side="right", padx=px(8))
        self.win.bind("<Control-Return>", lambda e: self.save())
        self.win.bind("<MouseWheel>", scroll_under_pointer, add="+")
        form.bind("<Configure>", self._size_body)
        try:
            self._clean = _cleaner(home.board)
        except PrivacyError:
            self._clean = None
        for key in ("result", "request"):
            self._values[key].trace_add("write", self._preview)
        self._state_changed()
        self.radios["confirmed" if check.state == "pending" else check.state].focus_set()

    def _size_body(self, event):
        # Keep actions reachable even with a long question or a large display font.
        height = min(event.widget.winfo_reqheight(), self.win.winfo_screenheight() - dots(self.win, 175))
        self.scroll.canvas.configure(height=height)
        if self.win.winfo_ismapped():
            bottom = self.win.winfo_screenheight() - height - dots(self.win, 140)
            if self.win.winfo_rooty() > bottom:
                self.win.geometry(f"+{max(0, self.win.winfo_x())}+{max(0, bottom)}")

    def _share_changed(self):
        """Offer the item's own name as wording. It is editable and previewed before saving."""
        if self.share.get() and not self.result.get().strip():
            confirmed = self.state.get() == "confirmed"
            self._offered = f"「{self.check.label}」を確認" if confirmed else self.check.label
            self._values["result"].set(self._offered)
            self.result.selection_range(0, "end")
        elif not self.share.get():
            self._withdraw_offer()
        self._show_fields()

    def _withdraw_offer(self):
        if self._offered and self.result.get() == self._offered:
            self._values["result"].set("")
        self._offered = ""

    def _state_changed(self):
        state = self.state.get()
        if state != self._last_state:
            self._withdraw_offer()
            # Restore an in-progress summary if the user switches back. Never turn
            # an old failure description into a newly shared success by accident.
            self._results[self._last_state] = self.result.get()
            self.share.set(False)
            self._values["result"].set(self._results.get(state, ""))
            if self.check.checked_at:
                if self._last_state == self.check.state and self.observed.get() == self.check.observed:
                    self._old_observation = self.observed.get()
                    self._values["observed"].set("")
                elif state == self.check.state and self._old_observation and not self.observed.get():
                    self._values["observed"].set(self._old_observation)
            self._last_state = state
        enabled = "disabled" if state == "pending" else "normal"
        self.result.configure(state=enabled)
        self.share_box.configure(state=enabled)
        if state == "pending":
            action = "判定を取り消す" if self.check.checked_at else "メモを保存"
        elif self.recheck:
            action = "再確認を保存"
        else:
            action = "訂正を保存" if self.correcting else "結果を保存"
        self.save_button.configure(text=action)
        self._show_fields()

    def _show_fields(self):
        issue = self.state.get() == "investigate"
        share = self.share.get()
        for key, visible in (("follow_up", issue), ("result", share), ("request", issue and share)):
            for widget in self._fields[key]:
                if visible:
                    widget.grid()
                else:
                    widget.grid_remove()
        self._preview()

    def _preview(self, *_):
        state = self.state.get()
        result = self._values["result"].get().strip()
        ask = self._values["request"].get().strip() if state == "investigate" else ""
        text = ""
        error = False
        if state == "pending":
            hint = (
                "判定を取り消すと、前の結果は履歴だけに残ります。"
                if self.check.checked_at
                else "判定だけでも保存できます。観測だけを残すと未確認のままです。"
            )
        elif not self.share.get():
            hint = "この項目は件数のみ。自分用の観測や次の手順は共有されません。"
            if result or ask:
                hint = "この項目は件数のみ。共有文は手元に保存します。チェックを付けると文面を確認できます。"
        elif self._clean is None:
            hint = "非表示の設定を読み取れません。共有をオフにして保存し、設定を確認してください。"
            error = True
        else:
            daily, request = shared_lines(state, result, ask, True, self._clean)
            day = self.check.checked_at[:10] if self.correcting else "今日"
            text = f"日報（{day}）\n{daily or '件数のみ'}\nAIへの追加依頼\n{request or '件数のみ'}"
            hint = "この項目の共有文　実際の値や個人情報は「自分用の観測」に残してください。"
            if "［非表示］" in text:
                reasons = dict.fromkeys(masking_reason(s) for s in (result, ask) if s and self._clean(s) != s)
                if reasons:
                    error = True
                    hint = f"{'・'.join(reasons)}を検出したため非表示にします。\n値を省いた例「会員番号の先頭ゼロが消える」"
        self.explanation.configure(text=hint, fg=ALERT if error else SOFT)
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", text)
        if text:
            for row in (1, 3):
                self.preview.tag_add("heading", f"{row}.0", f"{row}.end")
        self.preview.configure(state="disabled", height=min(6, max(4, len(text.splitlines()))))
        if text:
            self._paper.grid()
        else:
            self._paper.grid_remove()

    def fill_example(self):
        self.state.set("investigate")
        self.share.set(False)
        self._state_changed()
        for key, text in (
            ("observed", work_sample.OBSERVED),
            ("result", work_sample.RESULT),
            ("request", work_sample.REQUEST),
            ("follow_up", work_sample.FOLLOW_UP),
        ):
            self._values[key].set(text)
        self.share_box.focus_set()

    def remove(self):
        if self.check_id and messagebox.askyesno(
            "項目を外す",
            "この項目と結果を現在の一覧・下書きから外しますか？\n以前の状態は履歴に残ります。",
            parent=self.win,
        ):
            self.home.change(
                lambda: self.home.board.remove_check(self.task, self.check_id),
                "確認項目を外しました。",
                win=self.win,
            )

    def save(self):
        state = self.state.get()
        if state == self.check.state == "pending" and not (
            self.observed.get().strip() or self.check.observed
        ):
            self.explanation.configure(text="観測を入力するか、本人の判定を選んでください。", fg=ALERT)
            return
        if self.share.get() and self._clean is None:
            self._preview()
            return
        values = {key: value.get() for key, value in self._values.items()}
        values.update(share=self.share.get(), recheck=self.recheck)
        if state == self.check.state == "pending":
            feedback = "観測を保存しました。判定は未確認のままです。"
        elif state == "pending":
            feedback = "判定を取り消しました。以前の結果は履歴に残ります。"
        elif self.correcting:
            feedback = f"{self.check.checked_at[:10]} の記録を訂正しました。日誌は自動で更新されません。"
        else:
            feedback = f"「{VERDICTS[state]}」を保存しました。下書きに反映しました。"
        self.home.change(
            lambda: self.home.board.review(self.task, self.check_id, state, **values),
            feedback,
            win=self.win,
        )


class StepPicker:
    """The previous version is read-only until the new target is adopted."""

    def __init__(self, home: WorkHome, task: Task, *, read_only: bool):
        self.home, self.task = home, task
        width = min(dots(home.root, 580), home.root.winfo_screenwidth() - dots(home.root, 50))
        self.win = dialog(home.root, "前の版で予定していた手順", width)
        self.win.rowconfigure(1, weight=1)
        intro = frame(self.win, padx=px(18), pady=px(12))
        intro.grid(row=0, sticky="ew")
        label(intro, "前の版で予定していた手順", bold=True, size=14).pack(anchor="w")
        message = (
            "手元の参考用です。ファイルの版を選び直すと、必要な手順だけを選べます。"
            if read_only else "未確認の項目に手順だけを表示します。判定、観測、共有の許可は引き継ぎません。"
        )
        label(intro, message, fg=SOFT, wraplength=width - dots(intro, 42)).pack(anchor="w", pady=(px(6), 0))
        self.scroll = Scroller(self.win, BASE)
        self.scroll.grid(row=1, sticky="nsew")
        self.scroll.canvas.configure(width=width, height=dots(self.win, 210))
        self.win.bind("<MouseWheel>", scroll_under_pointer, add="+")
        self.boxes, self.selected = {}, {}
        for step in home.step_options:
            card = frame(self.scroll.body, padx=px(12), pady=px(8))
            card.pack(fill="x", padx=px(12), pady=(px(8), 0))
            if read_only:
                label(card, step.label, bold=True, wraplength=width - dots(card, 84)).pack(anchor="w")
            else:
                variable = tk.BooleanVar(self.win, step.selected)
                box = toggle(
                    card, step.label, variable=variable, size=11, bold=True,
                    wraplength=width - dots(card, 100),
                )
                self.boxes[step.check_id], self.selected[step.check_id] = box, variable
                box.pack(anchor="w")
                self.scroll.watch(box, card)
            follow_up = label(card, step.instruction, fg=BRAND, wraplength=width - dots(card, 95))
            follow_up.pack(anchor="w", padx=(px(20), 0))
        actions = frame(self.win, padx=px(18), pady=px(12))
        actions.grid(row=2, sticky="ew")
        self.back = button(actions, "戻る", self.win.destroy)
        self.back.pack(side="left")
        if not read_only:
            self.apply = button(actions, "手順だけ使う", self.save, kind="primary")
            self.apply.pack(side="right")
            for variable in self.selected.values():
                variable.trace_add("write", self._changed)
            self._changed()
        next(iter(self.boxes.values()), self.back).focus_set()

    def _changed(self, *_):
        chosen = {key for key, var in self.selected.items() if var.get()}
        current = {s.check_id for s in self.home.step_options if s.selected}
        self.apply.configure(
            state="normal" if chosen != current else "disabled",
            text="手順の選択を解除" if current and not chosen else "手順だけ使う",
        )

    def save(self):
        board = self.home.board
        ids = tuple(key for key, var in self.selected.items() if var.get())
        self.home.change(
            lambda: use_steps(board, self.task, ids),
            "選んだ手順を表示しました。判定は未確認のままです。" if ids else "手順の選択を解除しました。",
            win=self.win,
        )


class ReturnPicker:
    def __init__(self, home: WorkHome, task: Task):
        self.home, self.task = home, task
        now = home.board.now()
        self.win = dialog(home.root, "戻る日時を選ぶ", dots(home.root, 420))
        form = frame(self.win, padx=px(22), pady=px(18))
        form.grid(sticky="nsew")
        form.columnconfigure(1, weight=1)
        label(form, task.title, bold=True, size=13, wraplength=px(370)).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, px(12))
        )
        self.days = [now.date() + timedelta(days=n) for n in range(60)]
        self.day = ttk.Combobox(
            form, state="readonly", font=(FONT, 11), width=16,
            values=[f"{d.month}/{d.day}({work_return.WEEKDAYS[d.weekday()]})" for d in self.days],
        )
        at = home._returns.get(task.id)
        # Without a time yet, the likeliest reason to come here is the start of next week.
        start = at if at and at > now else None
        day = start.date() if start else now.date() + timedelta(days=7 - now.weekday())
        self.day.current(min((day - now.date()).days, len(self.days) - 1))
        self.clock = ttk.Combobox(
            form, font=(FONT, 11), width=8, values=[f"{h}:{m:02}" for h in range(7, 21) for m in (0, 30)],
        )
        self.clock.set(f"{start.hour}:{start:%M}" if start else "9:00")
        for row, (name, field) in enumerate((("日付", self.day), ("時刻", self.clock)), 1):
            label(form, name).grid(row=row, column=0, sticky="w", padx=(0, px(14)))
            field.grid(row=row, column=1, sticky="w", pady=px(5), ipady=px(3))
        self.info = label(form, "通知は、アプリが動いている間に出ます。", fg=SOFT, wraplength=px(370))
        self.info.grid(row=3, column=0, columnspan=2, sticky="w", pady=px(8))
        self.save_button = button(form, "この日時にする", self.save, kind="primary")
        self.save_button.grid(row=4, column=1, sticky="e", pady=(px(8), 0))
        self.win.bind("<Return>", lambda _: self.save())
        self.day.focus_set()

    def save(self):
        try:
            at = work_return.parse(self.days[self.day.current()], self.clock.get(), self.home.board.now())
        except ValueError as exc:
            self.info.configure(text=str(exc), fg=ALERT)
            self.clock.focus_set()
            return
        self.win.destroy()
        self.home._set_return(self.task, at)


DRAFT_NAMES = {
    "daily": "日報",
    "request": "AIへの追加依頼",
    "handoff": "次の自分へ",
    "history": "案件別の履歴",
}


class DraftEditor:
    def __init__(self, home: WorkHome, task: Task, drafts: Drafts, tab: str):
        self.home, self.board, self.task, self.drafts = home, home.board, task, drafts
        self.win = dialog(home.root, "下書きを編集", dots(home.root, 690))
        self.win.rowconfigure(0, weight=1)
        body = frame(self.win, padx=px(20), pady=px(18))
        body.grid(sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(3, weight=1)
        bar = frame(body)
        bar.grid(row=0, column=0, sticky="ew")
        self.tabs = {
            key: button(bar, name, lambda k=key: self.switch(k)) for key, name in DRAFT_NAMES.items()
        }
        for item in self.tabs.values():
            item.pack(side="left", padx=(0, px(6)))
        context = frame(body)
        context.grid(row=1, column=0, sticky="ew", pady=(px(14), px(8)))
        self.scope = label(context, "", bold=True, wraplength=px(440))
        self.scope.pack(side="left", fill="x", expand=True)
        self.day = drafts.source.day
        self.days = [self.day, *sorted(drafts.previous_days, reverse=True)]
        self.reports = {self.day: drafts.daily, **drafts.previous_days}
        self.day_edits = self.reports.copy()
        self._saved_reports = self.reports.copy()
        self.picks = {
            day: {line.key for line in drafts.work.get(day, ()) if line.chosen} for day in self.days
        }
        self.day_picker = ttk.Combobox(
            context, state="readonly", width=17, font=(FONT, 10),
            values=[f"{day}（今日）" if day == self.day else str(day) for day in self.days],
        )
        self.day_picker.current(0)
        self.day_picker.bind("<<ComboboxSelected>>", self._change_day)
        self.work = frame(body)
        self.work.grid(row=2, column=0, sticky="ew", pady=(0, px(8)))
        self.work.columnconfigure(0, weight=1)
        label(self.work, "この日に動かした仕事　選んだ行だけ日報に入ります", fg=SOFT).grid(row=0, column=0, sticky="w")
        self.pick_all = button(self.work, "仕事をすべて選ぶ", self._pick_all, kind="outline", pady=px(2))
        self.pick_all.grid(row=0, column=1, sticky="e")
        self.work_list = frame(self.work, BASE)
        self.work_boxes: dict[tuple[str, str], ttk.Checkbutton] = {}
        paper = frame(body, LINE, padx=1, pady=1)
        paper.grid(row=3, column=0, sticky="nsew")
        self.text = tk.Text(
            paper,
            font=(FONT, 12),
            fg=INK,
            bg=PAPER,
            padx=px(12),
            pady=px(12),
            wrap="char",
            undo=True,
            height=10,
            width=61,
            relief="flat",
            spacing3=px(5),
        )
        scroll = ttk.Scrollbar(paper, command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.text.pack(fill="both", expand=True)
        self.info = label(body, "", fg=SOFT, wraplength=px(625))
        self.info.grid(row=4, column=0, sticky="w", pady=(px(10), px(6)))
        actions = frame(body)
        actions.grid(row=5, column=0, sticky="ew", pady=(px(8), 0))
        self.close_button = button(actions, "閉じる", self.close)
        self.close_button.pack(side="left")
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.win.bind("<Escape>", self.close)
        self.copy_button = button(actions, "コピー", self.copy, kind="primary", padx=px(20))
        self.copy_button.pack(side="right")
        self.note_button = button(actions, "日誌に反映…", self.save_note)
        self.review: JournalReview | None = None
        self.active = None
        self.edits = {key: getattr(drafts, key) for key in DRAFT_NAMES}
        self.switch(tab)
        self.tabs[tab].focus_set()
        self.text.bind("<Tab>", lambda e: self._leave_text(forward=True))
        self.text.bind("<Shift-Tab>", lambda e: self._leave_text(forward=False))
        self.win.bind("<Control-Shift-C>", lambda event: self.copy())

    def close(self, _event=None):
        if getattr(self.win, "_saving", False) or self.review is not None:
            return
        self.edits[self.active] = self.value()
        self.day_edits[self.day] = self.edits["daily"]
        changed = [
            f"{day} の日報" for day, value in self.day_edits.items() if value != self._saved_reports[day]
        ]
        changed.extend(
            DRAFT_NAMES[key] for key, value in self.edits.items()
            if key != "daily" and value != getattr(self.drafts, key)
        )
        if changed and not messagebox.askyesno(
            "下書きを閉じる",
            f"{'、'.join(changed[:3])}{' ほか' if len(changed) > 3 else ''}に未保存の編集があります。\n"
            "編集した文を破棄して閉じますか？\n「いいえ」で下書きに戻れます。",
            default="no",
            parent=self.win,
        ):
            return
        self.win.destroy()

    def _leave_text(self, *, forward):
        target = self.text.tk_focusNext() if forward else self.text.tk_focusPrev()
        target.focus_set()
        return "break"

    def value(self) -> str:
        return self.text.get("1.0", "end-1c")

    def _change_day(self, event=None):
        index = self.day_picker.current()
        if index < 0 or self.active != "daily":
            return
        self.day_edits[self.day] = self.value()
        self.day = self.days[index]
        self.edits["daily"] = self.day_edits[self.day]
        self.active = None
        self.switch("daily")

    def _show_work(self):
        lines = self.drafts.work.get(self.day, ()) if self.active == "daily" else ()
        if not lines:
            self.work.grid_remove()
            return
        self.work_list.destroy()
        # A scrollbar taller than a short list would toggle its own visibility forever.
        scroller = Scroller(self.work, BASE) if len(lines) > 4 else None
        self.work_list = scroller or frame(self.work, BASE)
        rows = scroller.body if scroller else self.work_list
        self.work_boxes = {}
        self._ticks = {}
        for line in lines:
            text = line.text
            if line.masked:
                text = f"{line.source}（{masking_reason(line.source)}を含むため載せられません）"
            tick = self._ticks[line.key] = tk.BooleanVar(self.win, line.key in self.picks[self.day])
            box = self.work_boxes[line.key] = toggle(
                rows,
                text if len(text) <= 46 else text[:45] + "…",
                variable=tick,
                command=lambda key=line.key: self._pick(self.picks[self.day] ^ {key}),
                state="disabled" if line.masked else "normal",
                padding=px(3),
            )
            box.pack(fill="x", padx=(px(8) if line.kind == "work" else px(30), px(8)))
            if scroller:
                scroller.watch(box)
        if scroller:
            scroller.canvas.configure(height=4 * box.winfo_reqheight())
        self.work_list.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(px(5), 0))
        self.work.grid()
        self._show_pick_all()

    def _pickable(self) -> set[tuple[str, str]]:
        return {s.key for s in self.drafts.work[self.day] if s.kind == "work" and not s.masked}

    def _show_pick_all(self):
        remaining = self._pickable() - self.picks[self.day]
        self.pick_all.configure(state="normal" if remaining else "disabled")

    def _pick_all(self):
        self._pick(self.picks[self.day] | self._pickable())

    def _pick(self, keys):
        before, self.picks[self.day] = self.reports[self.day], set(keys)
        after = self.reports[self.day] = self.drafts.report(self.day, keys)
        value = revise(self.value(), before, after)
        self.text.edit_separator()
        self.text.delete("1.0", "end")
        self.text.insert("1.0", value)
        for key, tick in self._ticks.items():
            tick.set(key in keys)
        self._show_pick_all()

    def switch(self, key):
        if self.active:
            self.edits[self.active] = self.value()
        self.active = key
        for name, item in self.tabs.items():
            item.configure(bg=BRAND if key == name else BASE, fg=PAPER if key == name else INK)
        self.day_picker.pack_forget()
        if key == "daily" and len(self.days) > 1:
            self.day_picker.pack(side="right")
        scope = {
            "daily": "全作業の確認結果　／　確認日を選択" if len(self.days) > 1 else f"{self.day}　全作業の確認結果",
            "request": f"依頼の対象　{self.task.title}",
            "handoff": f"作業の続き　{self.task.title}",
            "history": f"案件　{self.task.project or '未指定のため、この作業のみ'}",
        }
        self.scope.configure(text=scope[key])
        self.text.delete("1.0", "end")
        self.text.insert("1.0", self.edits[key])
        self.text.edit_reset()
        self._show_work()
        self.note_button.pack_forget()
        if key == "daily":
            self.note_button.pack(side="right", padx=px(10))
        privacy = (
            "共有前に内容をご確認ください。ここから外部に送信されることはありません。"
            if key in ("daily", "request")
            else "自分用です。作業名や手元のメモが含まれるため、共有にはご注意ください。"
        )
        reminder = (
            "日誌に反映した追記は、次の反映時に残すか選べます。未反映の編集は閉じると消えます。"
            if key == "daily" else "編集はこの画面を閉じるまで保持します。"
        )
        if key == "daily" and self.day != self.drafts.source.day:
            privacy = f"{self.day} に確認した当時の版です。訂正・取消を反映し、日誌は操作するまで変更しません。"
        self.info.configure(text=privacy + "\n" + reminder, fg=SOFT)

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
        if self.active != "daily" or self.review is not None:
            return
        value, day = self.value(), self.day
        generated = self.reports[day]
        # A line the user has reworded is already kept as their own text.
        kept = [s for s in self.drafts.work.get(day, ()) if s.text in value.split("\n")]
        picks = frozenset(self.picks[day])

        def unchanged():
            return self.win.winfo_exists() and self.active == "daily" and self.day == day and self.value() == value

        def failed(reason):
            self.status(f"日誌に反映できませんでした。{reason}", True)

        def commit(preview: EntryPreview, choice):
            self.review = None
            if choice is None:
                self.status("日誌への反映を取り消しました。")
                return
            if not unchanged():
                failed("日報が変わりました。もう一度下書きを確認してください。")
                return

            def write():
                with self.board.export_lock():
                    check_sources(self.board, self.drafts)
                    path = save_entry(self.board.cfg, preview, choice=choice)
                # The note is written. Failing to remember the ticks must not report otherwise.
                try:
                    remember(self.board, day, kept, picks)
                except (OSError, ValueError, sqlite3.Error):
                    return path, "　選んだ仕事は記憶できませんでした。次回は選び直してください。"
                return path, ""

            restore = lock_editor(self.win)

            def saved(result):
                path, caution = result
                restore()
                if choice == "keep" and preview.kept != value and unchanged():
                    self.text.delete("1.0", "end")
                    self.text.insert("1.0", preview.kept)
                self._saved_reports[day] = preview.kept if choice == "keep" else value
                self.status(f"日誌に反映しました。{path.name}{caution}")

            def write_failed(reason):
                restore()
                failed(reason)

            self.home._run(write, saved, failure=write_failed)

        def confirm(preview: EntryPreview):
            if not unchanged():
                failed("日報が変わりました。もう一度下書きを確認してください。")
            elif preview.previous is None:
                approved = messagebox.askyesno(
                    "日誌に反映",
                    f"{preview.day} の「作業の確認結果」欄をこの日報で作成します。"
                    f"\n手書きの本文と既存の日報欄は保ちます。\n\n{preview.path}",
                    parent=self.win,
                )
                commit(preview, "keep" if approved else None)
            else:
                self.review = JournalReview(self.win, preview, lambda choice: commit(preview, choice))

        self.home._run(
            lambda: preview_entry(self.board.cfg, day, value, generated=generated),
            confirm,
            failure=failed,
            waiting="日誌の保存先を確認しています…",
        )
