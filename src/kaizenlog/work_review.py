"""One week or month of the home's own records. The older journal stays separate, so nothing counts twice."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from tkinter import ttk
from typing import TYPE_CHECKING, Literal

from .work_drafts import _cleaner
from .work_report import _MOVED
from .work_ui import ALERT, BASE, BRAND, FONT, INK, LINE, PAPER, SOFT, button, dialog, dots, frame, label, px
from .workspace import _COLUMNS, Board, Task, _decode

if TYPE_CHECKING:
    from .work_home import WorkHome

Kind = Literal["week", "month"]
_ABOUT = "このホームの記録だけを集計します。「日誌・詳細」の月報とは別で、合算しません。"


@dataclass(frozen=True)
class Period:
    kind: Kind
    first: date
    last: date

    @classmethod
    def around(cls, kind: Kind, day: date) -> Period:
        if kind == "week":
            first = day - timedelta(days=day.weekday())
            return cls(kind, first, first + timedelta(days=6))
        first = day.replace(day=1)
        return cls(kind, first, (first + timedelta(days=31)).replace(day=1) - timedelta(days=1))

    def moved(self, step: Literal[-1, 1]) -> Period:
        edge = self.first if step < 0 else self.last
        return self.around(self.kind, edge + timedelta(days=step))

    def __str__(self) -> str:
        if self.kind == "month":
            return f"{self.first.year}年{self.first.month}月"
        return f"{self.first.year}年{self.first.month}/{self.first.day}〜{self.last.month}/{self.last.day}"


@dataclass(frozen=True)
class Entry:
    task: Task
    days: int


@dataclass(frozen=True)
class Review:
    period: Period
    entries: tuple[Entry, ...]
    confirmed: int
    issues: int

    @property
    def summary(self) -> str:
        done = sum(e.task.status == "done" for e in self.entries)
        return (
            f"動かした作業 {len(self.entries)}件　完了 {done}件　"
            f"確認済み {self.confirmed}件　要調査 {self.issues}件"
        )


def read_review(board: Board, period: Period) -> Review:
    """Each job as it stood at the end of the period, under its current name and project."""
    current = {t.id: t for t in board.tasks()}
    if not current:
        return Review(period, (), 0, 0)
    marks = ",".join("?" * len(_MOVED))
    with board._connection() as db:
        rows = db.execute(
            f"""SELECT {_COLUMNS}, days FROM events JOIN (
                SELECT MAX(seq) AS final, COUNT(DISTINCT CASE WHEN event IN ({marks}) THEN substr(at, 1, 10) END)
                AS days FROM events WHERE substr(at, 1, 10) BETWEEN ? AND ? GROUP BY task_id
            ) ON seq = final WHERE days > 0 ORDER BY seq""",
            (*_MOVED, period.first.isoformat(), period.last.isoformat()),
        ).fetchall()
    entries = []
    for *row, days in rows:
        task = _decode(tuple(row))
        now = current.get(task.id)
        if now:
            entries.append(Entry(replace(task, title=now.title, project=now.project), days))
    checks = [
        check for day, items in board.past_checks(period.last + timedelta(days=1)).items()
        if day >= period.first for check in items
    ]
    return Review(
        period, tuple(entries), sum(c.state == "confirmed" for c in checks),
        sum(c.state == "investigate" for c in checks),
    )


def render(review: Review, clean: Callable[[str], str] = str) -> tuple[str, int]:
    """The text, and how many jobs lost some of their words to the privacy rules."""
    heading = f"{review.period} の振り返り\n{review.summary}"
    if not review.entries:
        return heading + "\n\nこの期間に動かした作業はありません。", 0
    groups: dict[str, list[Entry]] = {}
    # Named projects first, then finished work, each in the order it was last touched.
    for item in sorted(review.entries, key=lambda e: (not e.task.project, e.task.status != "done")):
        groups.setdefault(item.task.project, []).append(item)
    lines, hidden = [heading], 0
    for project, items in groups.items():
        lines.append("")
        if len(groups) > 1 or project:
            lines.append(f"■ {clean(project) if project else '案件未指定'}")
        for task, days in ((e.task, e.days) for e in items):
            done = task.status == "done"
            step = "" if done else task.next_step
            title, plan = clean(task.title), clean(step) if step else ""
            hidden += (title, plan, clean(project) if project else "") != (task.title, step, project)
            lines.append(
                f"{'完了' if done else '途中'}　{title}" + (f"（{days}日）" if days > 1 else "")
                + (f"　次に　{plan}" if plan else "")
            )
    return "\n".join(lines), hidden


class ReviewWindow:
    def __init__(self, home: WorkHome):
        self.home, self.board = home, home.board
        self.today = self.board.now().date()
        self.review: Review | None = None
        self.win = dialog(home.root, "振り返り", dots(home.root, 640))
        self.win.rowconfigure(0, weight=1)
        body = frame(self.win, padx=px(20), pady=px(18))
        body.grid(sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(1, weight=1)
        bar = frame(body)
        bar.grid(row=0, sticky="ew", pady=(0, px(10)))
        self.kinds = {
            kind: button(bar, name, lambda k=kind: self._switch(k), padx=px(16))
            for kind, name in (("week", "週"), ("month", "月"))
        }
        for control in self.kinds.values():
            control.pack(side="left", padx=(0, px(6)))
        self.next_button = button(bar, "次へ", lambda: self.load(self.period.moved(1)), kind="quiet")
        self.next_button.pack(side="right")
        self.name = label(bar, "", bold=True, size=11, anchor="center", width=20)
        self.name.pack(side="right")
        self.previous_button = button(bar, "前へ", lambda: self.load(self.period.moved(-1)), kind="quiet")
        self.previous_button.pack(side="right")
        paper = frame(body, LINE, padx=1, pady=1)
        paper.grid(row=1, sticky="nsew")
        self.text = tk.Text(
            paper, font=(FONT, 12), fg=INK, bg=PAPER, padx=px(12), pady=px(12), wrap="char", height=14, width=58,
            relief="flat", spacing3=px(5), state="disabled",
        )
        scroll = ttk.Scrollbar(paper, command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.text.pack(fill="both", expand=True)
        self.info = label(body, fg=SOFT, wraplength=px(590))
        self.info.grid(row=2, sticky="w", pady=px(8))
        self._say(_ABOUT)
        actions = frame(body)
        actions.grid(row=3, sticky="ew")
        button(actions, "閉じる", self.win.destroy).pack(side="left")
        self.copy_button = button(actions, "コピー", self.copy, kind="primary", padx=px(20), state="disabled")
        self.copy_button.pack(side="right")
        self.load(Period.around("week", self.today))
        self.kinds["week"].focus_set()

    def _say(self, text: str, color: str = SOFT):
        self.info.configure(text=text, fg=color)

    def _switch(self, kind: Kind):
        # Stay near the period on screen, but never open one that has not begun.
        self.load(Period.around(kind, min(self.period.last, self.today)))

    def load(self, period: Period):
        """Read apart from the home's own work, so a press is never dropped. The latest press wins."""
        if period.first > self.today:
            return
        self.period = period
        future = self.home.executor.submit(read_review, self.board, period)

        def finish():
            if period != self.period:
                return
            if not future.done():
                self.win.after(20, finish)
                return
            failed = future.exception()
            if failed:
                from .work_home import _error

                # The period read before is still on screen, so the next press starts from it.
                if self.review:
                    self.period = self.review.period
                self._say("読み込めませんでした。 " + _error(failed), ALERT)
                return
            self.review = review = future.result()
            self._say(_ABOUT)
            self.name.configure(text=str(period))
            self.next_button.configure(state="normal" if period.last < self.today else "disabled")
            for kind, control in self.kinds.items():
                chosen = kind == period.kind
                control.configure(bg=BRAND if chosen else BASE, fg=PAPER if chosen else INK)
            self.copy_button.configure(state="normal" if review.entries else "disabled")
            self.text.configure(state="normal")
            self.text.delete("1.0", "end")
            self.text.insert("1.0", render(review)[0])
            self.text.configure(state="disabled")

        # Tk drops this timer with the window, so a read that ends after closing shows nothing.
        self.win.after(10, finish)

    def copy(self):
        if not self.review:
            return
        text, hidden = render(self.review, _cleaner(self.board))
        try:
            self.win.clipboard_clear()
            self.win.clipboard_append(text)
        except tk.TclError:
            self._say("コピーできませんでした。もう一度お試しください。", ALERT)
            return
        note = f"3桁以上の数字やパスなどを含む{hidden}件は、その文を［非表示］に置き換えました。" if hidden else ""
        self._say("コピーしました。" + note, BRAND)
