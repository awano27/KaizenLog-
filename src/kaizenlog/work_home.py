"""Primary local work screen. The existing journal tools remain a separate view."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from tkinter import filedialog, messagebox, ttk
from uuid import uuid4

from . import work_files, work_sample
from .config import Config, LLMConfig, default_config_path
from .work_drafts import CURRENT, make_drafts, snapshot
from .work_forms import DRAFT_NAMES, CheckEditor, DraftEditor
from .work_ui import (
    ALERT,
    BASE,
    BRAND,
    DARK,
    FONT,
    LINE,
    MINT,
    PAPER,
    SOFT,
    WARM,
    Scroller,
    button,
    clear,
    dialog,
    entry,
    frame,
    label,
    scroll_under_pointer,
)
from .workspace import VERDICTS, Board, Task, setup_local

_PAGE_SIZE = 12


def _matches(task: Task, query: str) -> bool:
    if not query:
        return True
    target = Path(task.target)
    fields = (
        task.project,
        task.title,
        target.parent.name,
        target.name,
        task.next_step,
        *(c.label for c in task.checks),
    )
    return any(query in text.casefold() for text in fields)


def _error(exc: Exception) -> str:
    if isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc):
        return "別の画面で保存中です。少し待ってからやり直してください。"
    if isinstance(exc, sqlite3.DatabaseError):
        return "作業記録を読み書きできません。保存先の空き容量、権限、ファイルの形式を確認してください。"
    if isinstance(exc, FileNotFoundError):
        return "ファイルが見つかりません。移動先を指定し直してください。"
    if isinstance(exc, PermissionError):
        return "アクセスできません。フォルダーの権限やファイルの使用状況を確認してください。"
    return str(exc) or "処理に失敗しました。保存先を確認してください。"


def _short(text: str, limit: int = 24) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class WorkHome:
    def __init__(self, root, details, executor, on_setup: Callable[[Path], None]):
        self.root = root
        self.details = details
        self.executor = executor
        self.on_setup = on_setup
        self.board: Board | None = None
        self.selected: Task | None = None
        self.sample: TemporaryDirectory | None = None
        self.sample_only = False
        self.example_id = ""
        self._deferred_config = None
        self._worker = None
        self._queued_capture = None
        self._saving_capture = None
        self._read_failed = False
        self.busy = False
        self.completed = False
        self.tasks: tuple[Task, ...] = ()
        self._detach = None
        self._check_notes: dict[str, str] = {}
        self._load_id = ""
        self._pending = None
        self._details_visible = False
        self._shell = frame(root, BASE)
        self.details.grid_remove()
        self._shell.grid(row=0, column=0, sticky="nsew")
        self._shell.columnconfigure(0, weight=1)
        self._shell.rowconfigure(1, weight=1)
        scale = max(1, root.winfo_fpixels("1i") / 96)
        width = min(round(1060 * scale), max(760, root.winfo_screenwidth() - 60))
        height = min(round(740 * scale), max(530, root.winfo_screenheight() - 115))
        root.geometry(f"{width}x{height}")
        root.minsize(min(width, 820), min(height, 550))
        root.bind("<MouseWheel>", scroll_under_pointer, add="+")
        root.bind("<Destroy>", self._on_destroy, add="+")
        root.bind("<F5>", self._reload, add="+")
        root.bind("<FocusIn>", self._refocus, add="+")
        self._page("KaizenLog")
        self.feedback("保存先を確認しています…")

    def _on_destroy(self, event):
        if event.widget is self.root:
            self._stop_drop()
            if self._pending is not None:
                self.root.after_cancel(self._pending)
            if self.sample:
                temp = self.sample
                if self._worker and not self._worker.done():
                    self._worker.add_done_callback(lambda _: temp.cleanup())
                else:
                    temp.cleanup()

    def _stop_drop(self):
        if self._detach:
            self._detach()
            self._detach = None

    def _page(self, heading):
        clear(self._shell)
        self.header = frame(self._shell, DARK, padx=22, pady=9)
        self.header.grid(row=0, column=0, sticky="ew")
        label(self.header, "KaizenLog", size=16, bold=True, fg=PAPER).pack(side="left")
        if heading != "KaizenLog":
            label(self.header, heading, fg="#b2ded2", bold=True).pack(side="left", padx=22)
        self.content = frame(self._shell, BASE)
        self.content.grid(row=1, column=0, sticky="nsew")
        bottom = frame(self._shell, PAPER, padx=22, pady=7)
        bottom.grid(row=2, column=0, sticky="ew")
        self.status = label(bottom, "", fg=SOFT, size=10, wraplength=750)
        self.status.pack(side="left", fill="x", expand=True)
        if self.board:
            self.refresh_button = button(bottom, "再読み込み  F5", self._reload, kind="quiet", pady=2)
            self.refresh_button.pack(side="right")

    def feedback(self, text: str, *, error: bool = False):
        self.status.configure(text=text, fg=ALERT if error else BRAND)

    def _run(self, operation, success, *, failure=None, waiting="保存しています…"):
        """Do filesystem work off the UI thread. Consume results only on the Tk thread."""
        if self.busy:
            self.feedback("処理中です。終わってからもう一度お試しください。")
            return
        self.busy = True
        self.feedback(waiting)
        future = self.executor.submit(operation)
        self._worker = future

        def finish():
            self._pending = None
            if not future.done():
                self._pending = self.root.after(20, finish)
                return
            self.busy = False
            self._worker = None
            try:
                value = future.result()
            except Exception as exc:  # noqa: BLE001 - surface worker failures at the Tk boundary
                reason = _error(exc)
                if self._queued_capture:
                    self._queued_capture = None
                    reason += "　待機中の作業は保存していません。"
                self.feedback(reason, error=True)
                if failure:
                    failure(reason)
                return
            success(value)
            if self._queued_capture and not self.busy:
                text, path = self._queued_capture
                self._queued_capture = None
                self.capture(path, memo=text)

        self._pending = self.root.after(10, finish)

    def welcome(self, problem: str = "") -> None:
        self._page("はじめに")
        panel = frame(self.content, padx=44, pady=36)
        panel.place(relx=0.5, rely=0.48, anchor="center")
        label(panel, "会議のあと、続きをすぐに。", size=21, bold=True).pack(anchor="w")
        label(panel, "ファイルか一行メモを残すと、次に確認することから再開できます。", fg=SOFT, size=11).pack(
            anchor="w", pady=(8, 28)
        )
        row = frame(panel)
        row.pack(fill="x")
        self.begin_button = button(row, "自分の仕事で始める", self.setup, kind="primary", padx=20, pady=10)
        self.begin_button.pack(side="left")
        self.try_sample_button = button(row, "サンプルで体験する", self.try_sample, padx=20, pady=10)
        self.try_sample_button.pack(side="left", padx=12)
        label(panel, "サンプルでは架空の受注管理データを使います。実際の記録には残りません。", fg=SOFT).pack(
            anchor="w", pady=(20, 0)
        )
        if problem:
            self.begin_button.configure(state="disabled")
            self.feedback(problem, error=True)
        else:
            self.feedback("記録はこのPCに保存します。AI・ActivityWatch・Obsidian の設定は不要です。")
            button(self.header, "詳しい初期設定", self.show_details, kind="header").pack(side="right")
        self._problem = problem

    def setup(self):
        if self.busy:
            return
        self._page("はじめに")
        panel = frame(self.content, padx=30, pady=23)
        panel.place(relx=0.5, rely=0.48, anchor="center")
        label(panel, "記録の保存先", size=18, bold=True).grid(row=0, column=0, sticky="w")
        vault = entry(panel, str(Path.home() / "Documents" / "KaizenLog"), width=52)
        vault.grid(row=1, column=0, sticky="ew", pady=14, ipady=5)

        def browse():
            path = filedialog.askdirectory(parent=self.root, title="このPCの保存先を選ぶ")
            if path:
                vault.delete(0, "end")
                vault.insert(0, path)

        button(panel, "変更…", browse).grid(row=1, column=1, padx=(8, 0))
        cfg_path = default_config_path()
        label(
            panel,
            f"設定ファイル　{cfg_path}\n\n"
            "選んだフォルダーに保存するもの\n"
            "・.kaizenlog/work.sqlite3　入力したメモ、確認履歴、指定したパスと版の情報\n"
            "・01 Daily Notes　日誌に反映したときだけ作る Markdown\n\n"
            "記録は暗号化されません。共有・同期されないフォルダーをお選びください。",
            fg=SOFT,
            wraplength=540,
        ).grid(row=2, column=0, columnspan=2, sticky="w")
        actions = frame(panel)
        actions.grid(row=3, column=0, columnspan=2, pady=(24, 0), sticky="ew")
        button(actions, "戻る", lambda: None if self.busy else self.welcome()).pack(side="left")

        def save():
            target = Path(vault.get().strip()).expanduser()
            self._run(lambda: setup_local(target, cfg_path), self.on_setup)

        self.setup_save_button = button(actions, "この場所で始める", save, kind="primary")
        self.setup_save_button.pack(side="right")
        self.feedback("フォルダーがなければ作成します。外部サービスへの送信やPCの自動計測は行いません。")

    def try_sample(self, *, standalone=False):
        if self.busy:
            return
        self.sample_only = standalone
        try:
            self.sample = TemporaryDirectory(prefix="kaizenlog-demo-", ignore_cleanup_errors=True)
        except OSError as exc:
            self.feedback(_error(exc), error=True)
            return
        cfg = Config(vault_dir=Path(self.sample.name), llm=LLMConfig(backend="none"))
        board = Board(cfg)

        def show(example_id):
            self.example_id = example_id
            self.start(cfg)

        def failed(reason):
            self.sample.cleanup()
            self.sample = None
            self.welcome(problem=reason)

        self._run(lambda: work_sample.seed(board), show, failure=failed, waiting="架空のCSVを用意しています…")

    def end_sample(self):
        if self.busy or not self.sample:
            return
        if self.sample_only:
            self.root.event_generate("<<CloseWorkHome>>")
            return
        self._stop_drop()
        self.board = self.selected = None
        self.tasks = ()
        self._check_notes.clear()
        self.sample.cleanup()
        self.sample = None
        if self._deferred_config:
            cfg, self._deferred_config = self._deferred_config, None
            self.start(cfg)
        else:
            self.welcome(self._problem)

    def show_details(self, *, initial=False):
        if (self.busy and not initial) or self.sample:
            return
        self._details_visible = True
        self._stop_drop()
        self._shell.grid_remove()
        self.details.grid()

    def show_home(self):
        self.details.grid_remove()
        self._shell.grid()
        self._details_visible = False
        if self.board:
            self._start_drop()
            self._reload()

    def _refocus(self, event):
        # Recheck on return from another application. Never open or modify a file on focus.
        if (
            event.widget is self.root
            and self.selected
            and self.selected.target
            and not self.busy
            and not self._details_visible
            and not self.root.grab_current()
        ):
            self._reload()

    def _reload(self, event=None):
        if self.board and not self.busy and not self._details_visible and not self.root.grab_current():
            self.refresh()

    def _start_drop(self):
        self._stop_drop()
        self._detach = work_files.install_drop(
            self.root, self.drop, lambda msg: self.feedback(msg, error=True)
        )
        if self._detach:
            self.hint.configure(
                text="一行メモは Enter で保存。ファイルかフォルダーをここにドロップしても保存できます。"
            )
        else:
            self.hint.configure(text="一行メモは Enter で保存。ファイルだけでも作業を残せます。")

    def start(self, cfg: Config):
        if self.sample and Path(cfg.vault_dir) != Path(self.sample.name):
            self._deferred_config = cfg
            return
        self.board = Board(cfg)
        self.completed = False
        self._query = ""
        self.selected = None
        self._details_visible = False
        self.details.grid_remove()
        self._shell.grid()
        self._page("サンプル体験中  ・  一時フォルダーに保存" if self.sample else "ホーム")
        if self.sample:
            self.exit_button = button(self.header, "体験を終了", self.end_sample, kind="header")
            self.exit_button.pack(side="right")
        else:
            self.detail_button = button(self.header, "日誌・詳細", self.show_details, kind="header")
            self.detail_button.pack(side="right")
            button(self.header, "保存先", self.location, kind="header").pack(side="right")
        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(1, weight=1)
        capture = frame(self.content, PAPER, padx=20, pady=12)
        capture.grid(row=0, column=0, sticky="ew")
        capture.columnconfigure(1, weight=1)
        label(capture, "作業を中断", bold=True, size=12).grid(row=0, column=0, padx=(0, 14))
        self.memo = entry(capture)
        self.memo.grid(row=0, column=1, ipady=5, sticky="ew")
        self.memo.bind("<Return>", lambda e: self.capture())
        self.save_button = button(capture, "保存", self.capture, kind="primary", padx=20)
        self.save_button.grid(row=0, column=2, padx=(8, 12))
        button(capture, "ファイルを選ぶ", self.pick_new).grid(row=0, column=3)
        button(capture, "フォルダー", lambda: self.pick_new(folder=True)).grid(row=0, column=4, padx=(6, 0))
        self.hint = label(capture, fg=SOFT, size=9)
        self.hint.grid(row=1, column=1, columnspan=4, sticky="w", pady=(4, 0))
        body = frame(self.content, BASE)
        body.grid(row=1, column=0, sticky="nsew", padx=18, pady=14)
        body.columnconfigure(0, weight=3, uniform="main")
        body.columnconfigure(1, weight=7, uniform="main")
        body.rowconfigure(0, weight=1)
        left = frame(body, BASE)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        tabs = frame(left, BASE)
        tabs.pack(fill="x", pady=(0, 8))
        self.current_tab = button(tabs, "中断・作業中", lambda: self.switch(False), kind="quiet", padx=6)
        self.current_tab.pack(side="left")
        self.done_tab = button(tabs, "完了", lambda: self.switch(True), kind="quiet", padx=6)
        self.done_tab.pack(side="right")
        self.search = frame(left, BASE)
        self.find_entry = entry(self.search, width=9)
        self.find_entry.pack(side="left", fill="x", expand=True, ipady=2)
        self.find_entry.bind("<Return>", lambda e: self.find_work())
        self.find_button = button(self.search, "検索", self.find_work, padx=6, pady=3)
        self.find_button.pack(side="left", padx=(4, 0))
        button(self.search, "全件", self.clear_search, kind="quiet", padx=4, pady=3).pack(side="left")
        self.pages = frame(left, BASE)
        self.newer_button = button(
            self.pages, "前へ", lambda: self.refresh(self._newer_id), kind="quiet", padx=6, pady=4
        )
        self.newer_button.pack(side="left")
        self.older_button = button(
            self.pages, "次へ", lambda: self.refresh(self._older_id), kind="quiet", padx=6, pady=4
        )
        self.older_button.pack(side="right")
        self.page_number = label(self.pages, fg=SOFT, size=9, anchor="center")
        self.page_number.pack(fill="x")
        self.list = Scroller(left, BASE)
        self.list.pack(fill="both", expand=True)
        self.right = Scroller(body)
        self.right.grid(row=0, column=1, sticky="nsew")
        self.report_bar = frame(self.content, PAPER, padx=20, pady=9)
        self.report_bar.grid(row=2, column=0, sticky="ew", pady=(0, 1))
        self.summary = label(self.report_bar, "", fg=BRAND, bold=True)
        self.summary.pack(side="left")
        self.draft_buttons = {}
        actions = frame(self.report_bar)
        actions.pack(side="right")
        for key, caption in DRAFT_NAMES.items():
            btn = button(
                actions,
                "日報の下書き" if key == "daily" else caption,
                lambda k=key: self.show_draft(k),
                kind="primary" if key == "daily" else "plain",
                padx=10,
            )
            btn.pack(side="left", padx=(6, 0))
            self.draft_buttons[key] = btn
        self._start_drop()
        self.refresh()
        self.memo.focus_set()

    def location(self):
        cfg = self.board.cfg
        messagebox.showinfo(
            "保存先と記録範囲",
            f"作業のメモ、確認履歴、参照先のパスと版の情報\n"
            f"{self.board.path}\n\n日誌の保存先\n{cfg.daily_notes_path}\n\n"
            "ファイルの内容は版の照合にだけ使います。記録は暗号化されません。\n"
            "このホームから外部サービスへの送信は行いません。",
            parent=self.root,
        )

    def pick_new(self, *, folder=False):
        choose = filedialog.askdirectory if folder else filedialog.askopenfilename
        path = choose(parent=self.root, title="中断する作業の対象を選ぶ")
        if path:
            self.capture(Path(path))

    def drop(self, path: Path):
        if self.root.grab_current():
            self.feedback("編集画面を閉じてから、もう一度ドロップしてください。", error=True)
            return
        self.capture(path)

    def capture(self, path: Path | None = None, *, memo=None):
        if self._read_failed:
            self.feedback("作業を読み込めないため保存を止めています。再読み込みしてください。", error=True)
            return
        text = self.memo.get() if memo is None else memo
        if not path and not text.strip():
            self.feedback("メモを一行入力するか、作業中のファイルを選んでください。", error=True)
            self.memo.focus_set()
            return
        if self.busy:
            if self._saving_capture == (text, path) or self._queued_capture == (text, path):
                return
            if self._queued_capture:
                self.feedback("先の作業が保存待ちです。今回の操作は保存されません。", error=True)
                return
            self._queued_capture = text, path
            self.feedback("処理が終わり次第、中断を保存します。")
            return
        board, intent = self.board, uuid4().hex
        self._saving_capture = text, path

        def saved(task):
            self._saving_capture = None
            if self.memo.get() == text:
                self.memo.delete(0, "end")
            self.completed = False
            self._reset_search()
            self.refresh(task.id, "中断を保存しました。作業名や次の一手は「編集」から追加できます。")

        def failed(reason):
            self._saving_capture = None

        self._run(lambda: board.create(text, path=path, task_id=intent), saved, failure=failed)

    def switch(self, done):
        if not self.busy:
            self.completed = done
            self._reset_search()
            self.refresh("")

    def _reset_search(self):
        self._query = ""
        self.find_entry.delete(0, "end")

    def clear_search(self):
        if not self.busy:
            self._reset_search()
            self.refresh("")

    def find_work(self):
        if not self.busy:
            self._query = self.find_entry.get().strip().casefold()
            self.refresh("")

    def refresh(self, selected_id=None, message="", *, focus_next=False):
        if self.busy:
            return
        board = self.board
        if selected_id is None and self.selected:
            selected_id = self.selected.id
        show_done = self.completed
        query = self._query

        def read():
            tasks = board.tasks()
            group = [t for t in tasks if (t.status == "done") == show_done and _matches(t, query)]
            selected = next((t for t in group if t.id == selected_id), group[0] if group else None)
            view = snapshot(board, selected.id if selected else "", home_tasks=tasks)
            return view, group, selected

        def display(data):
            self._read_failed = False
            if hasattr(self, "check_entry") and self.check_entry.winfo_exists():
                self._check_notes[self._load_id] = self.check_entry.get()
            self.view, group, self.selected = data
            self.tasks = self.view.tasks
            confirmed, issues = self.view.today_counts
            self.summary.configure(text=f"今日  ・  確認済み {confirmed}    要調査 {issues}")
            for key, btn in self.draft_buttons.items():
                enabled = self.selected or (key == "daily" and self.tasks)
                btn.configure(state="normal" if enabled else "disabled")
            self._show_list(group)
            self.right.reset()
            if self.selected:
                self._show_task(self.selected, self.view.state(self.selected))
                if focus_next and not self.memo.get() and not self._check_notes.get(self.selected.id):
                    remaining = next((c for c in self.selected.checks if c.state == "pending"), None)
                    if remaining and remaining.id in self.check_buttons:
                        self.check_buttons[remaining.id].focus_set()
                    elif self.selected.event == "resume" and not self.selected.checks:
                        self.check_entry.focus_set()
                    else:
                        self.draft_buttons["daily"].focus_set()
            else:
                panel = frame(self.right.body, padx=28, pady=32)
                panel.pack(fill="x")
                if query:
                    label(panel, "条件に合う作業がありません。", bold=True, size=14).pack(anchor="w")
                    label(
                        panel,
                        "案件名、作業名、ファイル名や確認項目の一部で探せます。",
                        fg=SOFT,
                        wraplength=410,
                    ).pack(anchor="w", pady=12)
                    button(panel, "すべての作業に戻る", self.clear_search).pack(anchor="w")
                elif show_done:
                    label(panel, "完了した作業はまだありません。", bold=True, size=14).pack(anchor="w")
                    label(panel, "「中断・作業中」から戻りたい仕事を選べます。", fg=SOFT).pack(
                        anchor="w", pady=12
                    )
                else:
                    label(
                        panel,
                        "次に開くファイルか、一行メモを残しましょう。",
                        bold=True,
                        size=14,
                        wraplength=450,
                    ).pack(anchor="w")
                    label(
                        panel,
                        "たとえば「見積書の合計をチェック」と上の欄に入れて Enter。\n"
                        "戻ったらここで、残っている確認を一つずつ進められます。",
                        fg=SOFT,
                        size=11,
                        wraplength=460,
                    ).pack(anchor="w", pady=14)
                    if not self.sample:
                        button(panel, "従来の日誌・案件履歴を開く", self.show_details).pack(
                            anchor="w", pady=10
                        )
            hint = "記録はこのPCに保存されます。"
            if self.sample:
                pending_example = self.selected and any(
                    c.id == self.example_id and c.state == "pending" for c in self.selected.checks
                )
                hint = (
                    "架空のデータです。「結果を記録」から表示例を試せます。"
                    if pending_example
                    else "サンプル体験中です。下のボタンから日報や次の依頼を確認できます。"
                )
            self.feedback(message or hint)

        def failed(reason):
            self._read_failed = True
            self.feedback(
                (message + "　" if message else "") + "一覧を更新できません。 " + reason, error=True
            )

        self._run(read, display, failure=failed, waiting="作業と対象ファイルを確認しています…")

    def _show_list(self, group):
        self.list.reset()
        active = sum(t.status != "done" for t in self.tasks)
        self.current_tab.configure(
            text=f"中断・作業中  {active}",
            fg=SOFT if self.completed else BRAND,
            font=(FONT, 11, "normal" if self.completed else "bold"),
        )
        self.done_tab.configure(
            text=f"完了  {len(self.tasks) - active}",
            fg=BRAND if self.completed else SOFT,
            font=(FONT, 10, "bold" if self.completed else "normal"),
        )
        # Building several thousand Tk widgets on every save blocks the whole window.
        # Search the complete group, but only build the page containing the selection.
        if self._query or len(group) > _PAGE_SIZE:
            self.search.pack(before=self.list, fill="x", pady=(0, 6))
        else:
            self.search.pack_forget()
        if len(group) > _PAGE_SIZE:
            start = group.index(self.selected) // _PAGE_SIZE * _PAGE_SIZE
            end = min(start + _PAGE_SIZE, len(group))
            self.pages.pack(before=self.list, side="bottom", fill="x")
            self.page_number.configure(text=f"{start + 1}–{end} / {len(group)}")
            self._newer_id = group[start - _PAGE_SIZE].id if start else ""
            self._older_id = group[end].id if end < len(group) else ""
            self.newer_button.configure(state="normal" if self._newer_id else "disabled")
            self.older_button.configure(state="normal" if self._older_id else "disabled")
            visible = group[start:end]
        else:
            self.pages.pack_forget()
            visible = group
        if not group:
            label(self.list.body, "該当する作業はありません", fg=SOFT).pack(anchor="w", padx=8, pady=12)
        selected_row = None
        for task in visible:
            chosen = task == self.selected
            item = frame(self.list.body, BRAND if chosen else LINE)
            item.pack(fill="x", pady=(0, 7))
            if chosen:
                selected_row = item
            bg = MINT if chosen else PAPER
            face = frame(item, bg, padx=12, pady=9)
            face.pack(fill="both", expand=True, padx=(4 if chosen else 1, 1), pady=1)
            meta = task.project or "案件未指定"
            label(face, f"{_short(meta, 12)}    {task.updated_at:%m/%d %H:%M}", fg=SOFT, size=9).pack(
                anchor="w"
            )
            label(face, _short(task.title, 18), bold=True, size=11, wraplength=206).pack(anchor="w", pady=3)
            status = {"paused": "中断", "active": "作業中", "done": "完了"}[task.status]
            checks = task.checks
            pending = sum(c.state == "pending" for c in checks)
            issues = sum(c.state == "investigate" for c in checks)
            count = (f"   未確認 {pending}" if pending else "") + (f"   要調査 {issues}" if issues else "")
            if self.view.state(task) not in (*CURRENT, "uninspected"):
                count = "   対象を再確認"
            label(face, status + count, fg=ALERT if issues else BRAND if chosen else SOFT, size=9).pack(
                anchor="w"
            )
            left = next((c for c in checks if c.state != "confirmed"), None)
            if left:
                label(face, _short(left.label, 32), fg=SOFT, wraplength=196, size=9).pack(anchor="w")
            if task.target:
                target = Path(task.target)
                folder = (
                    "サンプル"
                    if self.sample and target.parent == Path(self.sample.name)
                    else target.parent.name
                )
                label(face, _short(folder + " / " + target.name, 25), fg=SOFT, size=9, wraplength=196).pack(
                    anchor="w"
                )
            face.configure(takefocus=True, highlightthickness=1, highlightbackground=bg, highlightcolor=BRAND)
            select = lambda e, key=task.id: self.refresh(key)
            for element in (face, *face.winfo_children()):
                element.configure(cursor="hand2")
                element.bind("<Button-1>", select)
            face.bind("<Return>", select)
            face.bind("<space>", select)
        if selected_row:
            self.list.update_idletasks()
            offset = selected_row.winfo_y() + selected_row.winfo_height() - self.list.winfo_height()
            if offset > 0:
                self.list.canvas.yview_moveto(offset / max(1, self.list.body.winfo_height()))

    def change(self, fn, message, *, win=None, on_saved=None):
        def saved(task):
            if win and win.winfo_exists():
                win.destroy()
            if on_saved:
                on_saved()
            self.completed = task.status == "done"
            if not _matches(task, self._query):
                self._reset_search()
            self.refresh(task.id, message, focus_next=task.event in ("resume", "judge", "correct"))

        def failed(reason):
            if win and win.winfo_exists():
                messagebox.showerror("保存できませんでした", reason, parent=win)

        self._run(fn, saved, failure=failed)

    def _show_task(self, task, state):
        self._load_id = task.id
        board = self.board
        panel = frame(self.right.body, padx=22, pady=15)
        panel.pack(fill="x")
        head = frame(panel)
        head.pack(fill="x")
        project = task.project or "案件未指定"
        label(
            head, f"{_short(project, 21)}   ・   {task.paused_at:%m/%d %H:%M} に中断", fg=SOFT, size=10
        ).pack(side="left")
        self.edit_button = button(head, "編集", lambda: self.edit(task), kind="quiet", pady=2)
        self.edit_button.pack(side="right")
        row = frame(panel)
        row.pack(fill="x", pady=(4, 12))
        if task.status == "done":
            action, fn = "作業に戻す", board.reopen
        elif task.status == "paused":
            action, fn = "再開する", board.resume
        else:
            action, fn = "中断する", board.pause
        feedback = {
            "再開する": "再開しました。確認結果と完了状態は変わりません。",
            "中断する": "中断を保存しました。",
            "作業に戻す": "中断・作業中に戻しました。",
        }
        self.resume_button = button(
            row, action, lambda: self.change(lambda: fn(task), feedback[action]), kind="primary", padx=17
        )
        self.resume_button.pack(side="right", padx=(6, 0))
        label(row, task.title, bold=True, size=16, wraplength=360).pack(side="left", fill="x", expand=True)
        self._file(panel, task, state)
        facts = frame(panel)
        facts.pack(fill="x", pady=(6, 4))
        checks = self.view.checks(task)
        unresolved = [c for c in checks if c.state != "confirmed"]
        next_action = next((c.follow_up for c in unresolved if c.follow_up), "")
        memo = task.next_step if next_action else ""
        if not next_action:
            next_action = task.next_step
        for i, (name, value) in enumerate(
            (
                ("次の一手", next_action),
                ("作業メモ", memo),
                ("進み具合", task.progress),
                ("AIの報告", task.ai_report),
            )
        ):
            if value:
                label(facts, name, fg=BRAND if i == 0 else SOFT, bold=True).grid(
                    row=i, column=0, padx=(0, 14), pady=3, sticky="nw"
                )
                label(facts, _short(value, 110), bold=i == 0, wraplength=405).grid(
                    row=i, column=1, pady=3, sticky="w"
                )
        frame(panel, LINE, height=1).pack(fill="x", pady=(7, 10))
        label(panel, "確認すること", bold=True, size=12).pack(anchor="w")
        self.check_buttons = {}
        for check in sorted(checks, key=lambda c: c.state == "confirmed"):
            line = frame(panel)
            line.pack(fill="x", pady=(5, 0))
            kind = check.state
            tint, ink = {"pending": (BASE, SOFT), "investigate": (WARM, ALERT), "confirmed": (MINT, BRAND)}[
                kind
            ]
            chip = frame(line, tint, padx=6, pady=3)
            chip.pack(side="left", anchor="n", pady=2)
            label(chip, VERDICTS[kind], fg=ink, bold=True, size=9, width=8, anchor="center").pack()
            if task.status != "done" and state in CURRENT:
                edit_check = button(
                    line,
                    "結果を記録" if kind == "pending" else "訂正・取消",
                    lambda c=check: self.check_result(task, c),
                    kind="plain" if kind == "pending" else "quiet",
                    padx=9,
                    pady=3,
                )
                edit_check.pack(side="right", anchor="n")
                self.check_buttons[check.id] = edit_check
            detail = frame(line)
            detail.pack(side="left", padx=10, fill="x", expand=True)
            label(detail, check.label, wraplength=265, bold=kind != "confirmed", pady=4).pack(anchor="w")
            if check.observed:
                label(detail, "観測　" + _short(check.observed, 68), fg=SOFT, size=9, wraplength=265).pack(
                    anchor="w"
                )
            if check.result and check.result != check.observed:
                label(detail, "判定　" + _short(check.result, 68), fg=ink, size=9, wraplength=265).pack(
                    anchor="w"
                )
        if task.status != "done":
            controls = frame(panel)
            controls.pack(fill="x", pady=(9, 5))
            self.check_entry = entry(controls, self._check_notes.get(task.id, ""))
            self.check_entry.pack(side="left", fill="x", expand=True, ipady=4)

            def add():
                value = self.check_entry.get()

                def clear_saved():
                    if self.check_entry.get() == value:
                        self.check_entry.delete(0, "end")

                self.change(
                    lambda: board.add_check(task, value), "確認項目を追加しました。", on_saved=clear_saved
                )

            self.check_entry.bind("<Return>", lambda e: add())
            self.add_button = button(controls, "項目を追加", add)
            self.add_button.pack(side="right", padx=(7, 0))
            self.complete_button = button(panel, "作業を完了", lambda: self.finish(task), kind="quiet")
            self.complete_button.pack(anchor="e", pady=(4, 0))

    def finish(self, task):
        if any(c.state != "confirmed" for c in task.checks):
            self.feedback("未確認または要調査の項目が残っています。確認結果を記録してください。", error=True)
            return
        if messagebox.askyesno(
            "作業を完了", f"「{task.title}」を完了に移しますか？\n完了の一覧から戻せます。", parent=self.root
        ):
            self.change(lambda: self.board.complete(task), "完了に移しました。")

    def check_result(self, task, check):
        if not self.busy:
            self.editor = CheckEditor(self, task, check)

    def show_draft(self, key):
        if self.busy or not self.tasks:
            return
        task = self.selected or self.tasks[0]
        board = self.board

        def show(drafts):
            if self.sample:
                drafts = work_sample.illustrate(drafts, task, self.example_id)
            self.drafts = DraftEditor(self, task, drafts, key)
            self.feedback("下書きを作成しました。編集してからコピーできます。")

        self._run(lambda: make_drafts(board, task), show, waiting="確認結果から下書きを作成しています…")

    def _file(self, panel, task: Task, state: str):
        board = self.board
        invalid = state not in ("none", "current")
        strip = frame(panel, WARM if invalid else BASE, padx=9, pady=8)
        strip.pack(fill="x")
        messages = {
            "missing": "対象が見つかりません。移動先を指定してください。",
            "changed": "保存後にファイルが変更されました。確認結果は以前の版のものです。",
            "unavailable": "読み取れません。ローカルの対象を指定し直してください。",
        }
        if invalid:
            self.file_message = label(strip, messages[state], fg=ALERT, bold=True, wraplength=430)
            self.file_message.pack(anchor="w", pady=(0, 6))
        line = frame(strip, strip.cget("bg"))
        line.pack(fill="x")
        folder = task.stamp.startswith("dir:")
        if folder:
            label(
                strip,
                "作業フォルダーだけを照合します。中のファイルの変更は検出しません。",
                fg=SOFT,
                wraplength=430,
                size=9,
            ).pack(anchor="w", pady=(0, 5))
        if task.target:
            button(
                line,
                _short(Path(task.target).name, 18),
                lambda: messagebox.showinfo("対象の場所（手元のみ）", task.target, parent=self.root),
                kind="quiet",
                padx=3,
                wraplength=140,
            ).pack(side="left")
        else:
            label(line, "対象はあとから追加できます", fg=SOFT, size=9).pack(side="left")
        self.folder_button = button(
            line, "フォルダー", lambda: self.choose_target(task, folder=True), kind="quiet", padx=5
        )
        self.folder_button.pack(side="right")
        self.attach_button = button(
            line,
            "ファイル再指定" if task.target else "ファイルを追加",
            lambda: self.choose_target(task),
            kind="quiet",
            padx=6,
        )
        self.attach_button.pack(side="right")
        if state == "current":
            self.open_button = button(
                line,
                "開く" if folder else "ファイルを開く",
                lambda: self._run(
                    lambda: board.open(task),
                    lambda _: self.feedback("既定のアプリに開く操作を依頼しました。"),
                    waiting="対象を再確認しています…",
                ),
                kind="outline",
                padx=10,
            )
            self.open_button.pack(side="right")
        elif state == "changed":
            self.version_button = button(
                line, "この版で確認", lambda: self.attach(task, Path(task.target)), kind="warn", padx=8
            )
            self.version_button.pack(side="right")

    def choose_target(self, task, folder=False):
        pick = filedialog.askdirectory if folder else filedialog.askopenfilename
        path = pick(parent=self.root, title="この作業で確認する対象を選ぶ")
        if path:
            self.attach(task, Path(path))

    def attach(self, task, path):
        if any(c.checked_at or c.observed for c in task.checks) and not messagebox.askyesno(
            "確認する対象を変更",
            "対象や版が変わると、判定をすべて未確認に戻します。\n"
            "以前の観測メモと結果は履歴に残ります。続けますか？",
            parent=self.root,
        ):
            return
        self.change(
            lambda: self.board.attach(task, path),
            "対象を保存しました。新しい版では項目を改めて確認してください。",
        )

    def edit(self, task: Task):
        if self.busy:
            return
        win = dialog(self.root, "作業を編集")
        form = frame(win, padx=22, pady=18)
        form.grid(sticky="nsew")
        form.columnconfigure(1, weight=1)
        label(form, "作業の続き", bold=True, size=16).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 14)
        )
        self.fields = {}
        for i, (key, name) in enumerate(
            (
                ("title", "作業名"),
                ("project", "案件名"),
                ("progress", "進み具合"),
                ("next_step", "次の一手"),
                ("ai_report", "AIの報告"),
            ),
            1,
        ):
            label(form, name).grid(row=i, column=0, sticky="w", padx=(0, 14))
            if key == "project":
                field = ttk.Combobox(
                    form,
                    font=(FONT, 11),
                    values=tuple(dict.fromkeys(t.project for t in self.tasks if t.project)),
                )
                field.set(task.project)
            else:
                field = entry(form, getattr(task, key), width=42)
            self.fields[key] = field
            field.grid(row=i, column=1, sticky="ew", pady=6, ipady=4)
        label(
            form,
            "作業名以外は任意です。AIの報告と本人の確認結果は分けて保存します。",
            fg=SOFT,
            wraplength=450,
        ).grid(row=6, column=0, columnspan=2, sticky="w", pady=10)

        def save():
            values = {name: field.get() for name, field in self.fields.items()}
            self.change(lambda: self.board.edit(task, **values), "作業の内容を保存しました。", win=win)

        self.dialog_save = button(form, "変更を保存", save, kind="primary")
        self.dialog_save.grid(row=7, column=1, sticky="e", pady=(10, 0))
        win.bind("<Return>", lambda e: save())
        self.fields["title"].focus_set()
