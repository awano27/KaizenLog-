"""Primary local work screen. The existing journal tools remain a separate view."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from tkinter import filedialog, messagebox, ttk
from uuid import uuid4

from . import work_files, work_return, work_sample, work_unsaved
from .config import Config, LLMConfig, default_config_path
from .work_drafts import CURRENT, make_drafts, snapshot
from .work_forms import DRAFT_NAMES, CheckEditor, DraftEditor, ReturnPicker, StepPicker
from .work_steps import previous_steps
from .work_suggestions import suggestion_count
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
    dots,
    entry,
    frame,
    label,
    lock_editor,
    modal,
    px,
    scroll_under_pointer,
)
from .work_quick import DesktopLink
from .work_unsaved import Unsaved
from .workspace import VERDICTS, Board, Task, setup_local

_PAGE_SIZE = 12
_RETURN_CHECK_MS = 10_000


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
        task.progress,
        task.ai_report,
        *(c.label for c in task.checks),
        *(c.follow_up for c in task.checks),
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
        self._prompting = False
        self._reload_pending = False
        self._auto_read = False
        self._after_read: Callable[[], None] | None = None
        self._status_error = False
        self._problem = ""
        self.busy = False
        self.completed = False
        self.tasks: tuple[Task, ...] = ()
        self._detach = None
        self._check_notes: dict[str, str] = {}
        self._pause_notes: dict[str, str] = {}
        self._kept = Unsaved()
        self._keep_timer = None
        self._listed = False
        self._load_id = ""
        self._pending = None
        self._return_timer = None
        self._returns: dict[str, datetime] = {}
        self._due: dict[str, datetime] = {}
        self._announced: dict[str, datetime] | None = None
        self._group: list[Task] = []
        self.link: DesktopLink | None = None
        self._details_visible = False
        self._shell = frame(root, BASE)
        self.details.grid_remove()
        self._shell.grid(row=0, column=0, sticky="nsew")
        self._shell.columnconfigure(0, weight=1)
        self._shell.rowconfigure(1, weight=1)
        width = min(dots(root, 1060), max(760, root.winfo_screenwidth() - dots(root, 60)))
        height = min(dots(root, 740), max(530, root.winfo_screenheight() - dots(root, 115)))
        root.geometry(f"{width}x{height}")
        root.minsize(min(width, dots(root, 820)), min(height, dots(root, 550)))
        root.bind("<MouseWheel>", scroll_under_pointer, add="+")
        root.bind("<Destroy>", self._on_destroy, add="+")
        root.bind("<F5>", self._reload, add="+")
        root.bind("<Control-f>", lambda _: self._focus_input("find_entry"), add="+")
        root.bind("<Alt-n>", lambda _: self._focus_input("memo"), add="+")
        root.bind("<Alt-p>", lambda _: self._focus_input("pause_entry"), add="+")
        root.bind("<Alt-r>", self._resume_shortcut, add="+")
        root.bind("<FocusIn>", self._refocus, add="+")
        root.bind("<KeyRelease>", self._keep_soon, add="+")
        self._page("KaizenLog")
        self.feedback("保存先を確認しています…")

    def _on_destroy(self, event):
        if event.widget is self.root:
            self._stop_drop()
            if self.link:
                self.link.stop()
            for timer in (self._pending, self._keep_timer, self._return_timer):
                if timer is not None:
                    self.root.after_cancel(timer)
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
        self.header = frame(self._shell, DARK, padx=px(22), pady=px(9))
        self.header.grid(row=0, column=0, sticky="ew")
        label(self.header, "KaizenLog", size=16, bold=True, fg=PAPER).pack(side="left")
        if heading != "KaizenLog":
            label(self.header, heading, fg="#b2ded2", bold=True).pack(side="left", padx=px(22))
        self.content = frame(self._shell, BASE)
        self.content.grid(row=1, column=0, sticky="nsew")
        bottom = frame(self._shell, PAPER, padx=px(22), pady=px(7))
        bottom.grid(row=2, column=0, sticky="ew")
        self.status = label(bottom, "", fg=SOFT, size=10, wraplength=px(750))
        self.status.pack(side="left", fill="x", expand=True)
        if self.board:
            self.refresh_button = button(bottom, "再読み込み  F5", self._reload, kind="quiet", pady=px(2))
            self.refresh_button.pack(side="right")
            self.undo_button = button(bottom, "登録を元に戻す", self._undo_create, kind="outline", pady=px(2))
        self._created: tuple[Task, str] | None = None

    def _offer_undo(self, created: tuple[Task, str] | None):
        self._created = created
        if created:
            self.undo_button.pack(side="right", padx=px(8))
        else:
            self.undo_button.pack_forget()

    def _undo_create(self):
        if self._wait_for_read(self._undo_create) or not self._created:
            return
        task, text = self._created
        board = self.board

        def undone(_):
            if not self.memo.get():
                self.memo.insert(0, text)
            self.memo.focus_set()
            self._forget(task, "登録を取り消しました。")

        self._run(lambda: board.delete(task), undone, waiting="登録を取り消しています…")

    def _forget(self, task: Task, message: str):
        """Drop an erased job's typed text too, before the next read can hold on to it."""
        self._offer_undo(None)
        self._pause_notes.pop(task.id, None)
        self._check_notes.pop(task.id, None)
        if self._load_id == task.id:
            self._load_id = ""
        self._keep_typed()
        self.refresh("", message)

    def _typed(self) -> Unsaved:
        """Text still on screen or held for another job, for jobs that can use it."""
        fields = {}
        for name, notes in (("pause_entry", self._pause_notes), ("check_entry", self._check_notes)):
            widget = getattr(self, name, None)
            if widget is not None and widget.winfo_exists():
                notes = {**notes, self._load_id: widget.get()}
            fields[name] = notes
        # Until the first read finishes, no job can be ruled out as deleted or done.
        known = {t.id for t in self.tasks if t.status != "done"} if self._listed else None
        usable = [
            {key: text for key, text in notes.items() if text.strip() and (known is None or key in known)}
            for notes in fields.values()
        ]
        memo = self.memo.get()
        return Unsaved(memo if memo.strip() else "", *usable)

    def _keep_soon(self, _event=None):
        if self.board and not self.sample:
            if self._keep_timer is not None:
                self.root.after_cancel(self._keep_timer)
            self._keep_timer = self.root.after(800, self._keep_typed)

    def _keep_typed(self) -> str:
        """Return the reason if the text could not be kept."""
        if self._keep_timer is not None:
            self.root.after_cancel(self._keep_timer)
            self._keep_timer = None
        if not self.board or self.sample:
            return ""
        typed = self._typed()
        if not typed and not self._kept:
            return ""
        # Another window may have replaced the file. Restore this window's text,
        # but clear only what this window put there.
        stored = work_unsaved.load(self.board)
        if stored != typed and (typed or stored == self._kept):
            try:
                work_unsaved.save(self.board, typed)
            except (OSError, ValueError) as exc:
                return _error(exc)
        self._kept = typed
        return ""

    def confirm_close(self) -> bool:
        reason = self._keep_typed()
        if not (reason and self._typed()):
            return True
        if self.link:
            self.link.show()
        return messagebox.askyesno(
            "書きかけを残せません",
            f"{reason}\n\n入力中の文を破棄して閉じますか？",
            default="no",
            icon="warning",
            parent=self.root,
        )

    def feedback(self, text: str, *, error: bool = False):
        self._status_error = error
        self.status.configure(text=text, fg=ALERT if error else BRAND)

    def _run(self, operation, success, *, failure=None, waiting="保存しています…"):
        """Do filesystem work off the UI thread. Consume results only on the Tk thread."""
        if self.busy or self._prompting:
            self.feedback("処理中です。終わってからもう一度お試しください。")
            return
        self.busy = True
        if waiting:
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
                self._drain_reload()
                return
            success(value)
            if self._queued_capture and not self.busy:
                text, path = self._queued_capture
                self._queued_capture = None
                self.capture(path, memo=text)
            self._drain_reload()

        self._pending = self.root.after(10, finish)

    def welcome(self, problem: str = "") -> None:
        self._page("はじめに")
        panel = frame(self.content, padx=px(44), pady=px(36))
        panel.place(relx=0.5, rely=0.48, anchor="center")
        label(panel, "仕事を中断しても、迷わず続きから。", size=20, bold=True).pack(anchor="w")
        label(panel, "ファイルか一行メモを残すと、次に確認することから再開できます。", fg=SOFT, size=11).pack(
            anchor="w", pady=(px(8), px(28))
        )
        row = frame(panel)
        row.pack(fill="x")
        self.begin_button = button(row, "自分の仕事で始める", self.setup, kind="primary", padx=px(20), pady=px(10))
        self.begin_button.pack(side="left")
        self.try_sample_button = button(row, "サンプルで体験する", self.try_sample, padx=px(20), pady=px(10))
        self.try_sample_button.pack(side="left", padx=px(12))
        label(panel, "サンプルでは架空の受注管理データを使います。実際の記録には残りません。", fg=SOFT).pack(
            anchor="w", pady=(px(20), 0)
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
        panel = frame(self.content, padx=px(24), pady=px(16))
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(2, weight=1)
        panel.place(relx=0.5, rely=0.5, anchor="center")
        label(panel, "記録の保存先", size=18, bold=True).grid(row=0, column=0, sticky="w")
        vault = entry(panel, str(Path.home() / "Documents" / "KaizenLog"), width=12)
        vault.grid(row=1, column=0, sticky="ew", pady=px(8), ipady=px(5))

        def browse():
            path = filedialog.askdirectory(parent=self.root, title="このPCの保存先を選ぶ")
            if path:
                vault.delete(0, "end")
                vault.insert(0, path)

        button(panel, "変更…", browse).grid(row=1, column=1, padx=(px(8), 0))
        cfg_path = default_config_path()
        info = Scroller(panel)
        info.grid(row=2, column=0, columnspan=2, sticky="nsew")
        description = label(
            info.body,
            f"設定ファイル　{cfg_path}\n\n"
            "作業履歴　.kaizenlog/work.sqlite3（メモ・確認結果・パスと版の情報）\n"
            "日誌　01 Daily Notes（日誌に反映したときに作成）",
            fg=SOFT,
            wraplength=px(540),
        )
        description.pack(anchor="w")
        warning = label(
            panel, "暗号化されません。共有・同期されないフォルダーを選んでください。",
            fg=ALERT, size=10, wraplength=px(540),
        )
        warning.grid(row=3, column=0, columnspan=2, pady=(px(10), 0), sticky="w")

        def fit(event):
            if event.widget is not self.content:
                return
            width = min(dots(panel, 630), max(320, event.width - dots(panel, 32)))
            description.configure(wraplength=width - dots(panel, 72))
            warning.configure(wraplength=width - dots(panel, 50))
            info.canvas.configure(height=description.winfo_reqheight() + 2)
            height = sum(
                widget.winfo_reqheight() for widget in (description, warning, actions, vault)
            ) + panel.grid_slaves(row=0)[0].winfo_reqheight() + dots(panel, 102)
            panel.place_configure(width=width, height=min(height, event.height - dots(panel, 22)))

        for key, direction in (("Up", -1), ("Down", 1)):
            info.canvas.bind(f"<{key}>", lambda _, n=direction: info.canvas.yview_scroll(n, "units"))
        info.canvas.configure(takefocus=True, highlightthickness=1, highlightbackground=PAPER, highlightcolor=BRAND)
        self.content.bind("<Configure>", fit)
        actions = frame(panel)
        actions.grid(row=4, column=0, columnspan=2, pady=(px(12), 0), sticky="ew")
        button(actions, "戻る", lambda: None if self.busy else self.welcome()).pack(side="left")

        def save():
            target = Path(vault.get().strip()).expanduser()
            self._run(lambda: setup_local(target, cfg_path), self.on_setup)

        self.setup_save_button = button(actions, "この場所で始める", save, kind="primary")
        self.setup_save_button.pack(side="right")
        vault.focus_set()
        vault.xview_moveto(1)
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
        self._pause_notes.clear()
        self.sample.cleanup()
        self.sample = None
        if self._deferred_config:
            cfg, self._deferred_config = self._deferred_config, None
            self.start(cfg)
        else:
            self.welcome(self._problem)
            self.begin_button.focus_set()
            if not self._problem:
                self.feedback("体験を終了しました。自分の仕事も一行から始められます。")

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
            and self.board
            and self.tasks
            and (any(task.target for task in self.tasks) or self.view.day != self.board.now().date())
            and not self._details_visible
            and not modal(self.root)
        ):
            self._reload(automatic=True)

    def _focus_input(self, name):
        if self._details_visible or not self.board or modal(self.root):
            return
        field = getattr(self, name, None)
        if field is not None and field.winfo_exists():
            field.focus_set()
            if name == "find_entry":
                field.selection_range(0, "end")
            return "break"

    def _resume_shortcut(self, event=None):
        if self._details_visible or not self.board or modal(self.root) or not self.selected:
            return
        # Repeating this key must never toggle an active job back to paused.
        if self.selected.status == "paused":
            self.resume_button.invoke()
        elif self.selected.status == "active" and not self.busy:
            self._focus_next()
        return "break"

    def _reload(self, event=None, *, automatic=False):
        if not self.board or self._details_visible or modal(self.root):
            return
        if self.busy or self._prompting:
            self._reload_pending = True
            return
        self.refresh(automatic=automatic)

    def _drain_reload(self):
        if self._reload_pending and not self.busy and not self._prompting:
            self._reload(automatic=True)

    def _wait_for_read(self, action: Callable[[], None]) -> bool:
        """Keep one user intent if returning to the app just started a read.

        Never replay a write. The callback holds the original task, entered
        values and version and runs only if the displayed target still matches.
        """
        if not self.busy and not self._prompting:
            return False
        if self._auto_read and self._after_read is None:
            self._after_read = action
            self.feedback("対象を照合しています。同じ作業と版を確認でき次第、操作を続けます。")
        return True

    def _prompt(self, ask, **kwargs):
        """Windows may deliver FocusIn *inside* a native dialog's event loop.

        Give the accepted action first use of the worker. Its read-after-write
        also satisfies any deferred refresh. On cancel, service the refresh now.
        """
        if self.busy or self._prompting:
            return None
        self._prompting = True
        try:
            result = ask(parent=self.root, **kwargs)
        finally:
            self._prompting = False
        if not result:
            self._drain_reload()
        return result

    def _start_drop(self):
        self._stop_drop()
        self._detach = work_files.install_drop(
            self.root, self.drop, lambda msg: self.feedback(msg, error=True)
        )
        self._show_hint()

    def _show_hint(self):
        if self.selected and self.selected.status == "active":
            text = "Enter で新規保存。今の作業を中断するには Alt + P で「次にすること」へ。"
        elif self.selected and self.selected.status == "paused":
            text = "Enter で新規保存。選択中の作業は Alt + R で再開できます。"
        elif self._detach:
            text = "Enter で新規保存。ファイルかフォルダーをドロップしても残せます。"
        else:
            text = "一行メモは Enter で保存。ファイルだけでも作業を残せます。"
        self.hint.configure(text=text)

    def start(self, cfg: Config):
        if self.sample and Path(cfg.vault_dir) != Path(self.sample.name):
            self._deferred_config = cfg
            return
        self.board = Board(cfg)
        self.completed = False
        self._query = ""
        self._filter = ""
        self.selected = None
        self.tasks = ()
        self._listed = False
        self._announced = None
        self._kept = Unsaved() if self.sample else work_unsaved.load(self.board)
        self._pause_notes = dict(self._kept.next_steps)
        self._check_notes = dict(self._kept.checks)
        self._read_failed = False
        self._reload_pending = False
        self._details_visible = False
        self.details.grid_remove()
        self._shell.grid()
        self._page("サンプル体験中  ・  一時フォルダーに保存" if self.sample else "ホーム")
        if self.sample:
            self.exit_button = button(self.header, "体験を終了", self.end_sample, kind="header")
            self.exit_button.pack(side="right")
            if not self.sample_only and not self._problem:
                self.use_own_button = button(
                    self.header, "自分の仕事で始める", self._use_own, kind="outline"
                )
                self.use_own_button.pack(side="right", padx=(px(4), px(8)))
        else:
            self.detail_button = button(self.header, "日誌・詳細", self.show_details, kind="header")
            self.detail_button.pack(side="right")
            button(self.header, "保存先", self.location, kind="header").pack(side="right")
            if self.link:
                self.desktop_button = button(self.header, "呼び出し・通知", self.link.settings, kind="header")
                self.desktop_button.pack(side="right")
        self.review_button = button(self.header, "振り返り", self.show_review, kind="header")
        self.review_button.pack(side="right")
        trouble = self.link.start() if self.link else ""
        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(1, weight=1)
        capture = frame(self.content, PAPER, padx=px(18), pady=px(9))
        capture.grid(row=0, column=0, sticky="ew")
        capture.columnconfigure(1, weight=1)
        label(capture, "新しい作業を残す", bold=True, size=11).grid(row=0, column=0, padx=(0, px(12)))
        self.memo = entry(capture, width=5)
        self.memo.grid(row=0, column=1, ipady=px(5), sticky="ew")
        self.memo.bind("<Return>", lambda e: self.capture())
        self.save_button = button(capture, "新規保存", self.capture, kind="primary", padx=px(14))
        self.save_button.grid(row=0, column=2, padx=(px(8), px(12)))
        self.pick_button = button(capture, "ファイルを選ぶ", self.pick_new)
        self.pick_button.grid(row=0, column=3)
        button(capture, "フォルダー", lambda: self.pick_new(folder=True)).grid(row=0, column=4, padx=(px(6), 0))
        self.hint = label(capture, fg=SOFT, size=9)
        self.hint.grid(row=1, column=1, columnspan=4, sticky="w", pady=(px(4), 0))
        body = frame(self.content, BASE)
        body.grid(row=1, column=0, sticky="nsew", padx=px(16), pady=px(10))
        body.columnconfigure(0, weight=3, uniform="main")
        body.columnconfigure(1, weight=7, uniform="main")
        body.rowconfigure(1, weight=1)
        left = frame(body, BASE)
        left.grid(row=0, rowspan=2, column=0, sticky="nsew", padx=(0, px(12)))
        tabs = frame(left, BASE)
        tabs.pack(fill="x", pady=(0, px(8)))
        self.current_tab = button(tabs, "中断・作業中", lambda: self.switch(False), kind="quiet", padx=px(6))
        self.current_tab.pack(side="left")
        self.done_tab = button(tabs, "完了", lambda: self.switch(True), kind="quiet", padx=px(6))
        self.done_tab.pack(side="right")
        self.search = frame(left, BASE)
        self.search.pack(fill="x", pady=(0, px(8)))
        self.find_entry = entry(self.search, width=9)
        self.find_entry.pack(side="left", fill="x", expand=True, ipady=px(2))
        self.find_entry.bind("<Return>", lambda e: self.find_work())
        self.find_entry.bind("<Escape>", lambda e: self.clear_search())
        self.find_button = button(self.search, "検索", self.find_work, padx=px(6), pady=px(3))
        self.find_button.pack(side="left", padx=(px(4), 0))
        button(self.search, "全件", self.clear_search, kind="quiet", padx=px(4), pady=px(3)).pack(side="left")
        self.pages = frame(left, BASE)
        self.newer_button = button(
            self.pages, "前へ", lambda: self.refresh(self._newer_id), kind="quiet", padx=px(6), pady=px(4)
        )
        self.newer_button.pack(side="left")
        self.older_button = button(
            self.pages, "次へ", lambda: self.refresh(self._older_id), kind="quiet", padx=px(6), pady=px(4)
        )
        self.older_button.pack(side="right")
        self.page_number = label(self.pages, fg=SOFT, size=9, anchor="center")
        self.page_number.pack(fill="x")
        self.list = Scroller(left, BASE)
        self.list.pack(fill="both", expand=True)
        self.filters = frame(body, BASE)
        self.filters.grid(row=0, column=1, sticky="ew", pady=(0, px(7)))
        self.filter_heading = label(self.filters, "残っている確認", bold=True, size=10)
        self.filter_heading.pack(side="left", padx=(0, px(6)))
        self.filter_buttons = {}
        for kind in ("pending", "investigate", "file"):
            control = button(self.filters, "", lambda key=kind: self.filter_by(key), kind="outline", padx=px(8))
            control.pack(side="left", padx=px(3))
            self.filter_buttons[kind] = control
        self.right = Scroller(body)
        self.right.grid(row=1, column=1, sticky="nsew")
        self.report_bar = frame(self.content, PAPER, padx=px(15), pady=px(7))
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
                padx=px(10),
            )
            btn.pack(side="left", padx=(px(6), 0))
            self.draft_buttons[key] = btn
        self._start_drop()
        self._compact = None
        self.content.bind("<Configure>", self._fit_home)
        self._fit_home()
        self.memo.insert(0, self._kept.memo)
        self.refresh(message=trouble or ("前回の書きかけを戻しました。" if self._kept else ""))
        self.memo.focus_set()

    def _fit_home(self, event=None):
        """Prefer shorter labels to clipped actions at large font scales."""
        if event and event.widget is not self.content:
            return
        width = event.width if event else self.root.winfo_width()
        compact = width < dots(self.root, 780)
        self.status.configure(wraplength=max(240, width - dots(self.root, 180)))
        if compact == self._compact:
            return
        self._compact = compact
        self.pick_button.configure(text="ファイル" if compact else "ファイルを選ぶ")
        if compact:
            self.filter_heading.pack_forget()
        else:
            self.filter_heading.pack(side="left", before=self.filter_buttons["pending"], padx=(0, px(6)))
        short = {"daily": "日報", "request": "AI依頼文", "handoff": "引き継ぎ", "history": "履歴"}
        for key, control in self.draft_buttons.items():
            full = "日報の下書き" if key == "daily" else DRAFT_NAMES[key]
            control.configure(text=short[key] if compact else full, padx=px(6) if compact else px(10))
        if hasattr(self, "view") and self.tasks:
            self._show_filters()
            self._show_counts()

    def _use_own(self):
        if self.busy or not self.sample or self.sample_only:
            return
        self.end_sample()
        if not self.board and not self._problem:
            self.setup()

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
        if self._wait_for_read(lambda: self.pick_new(folder=folder)):
            return
        choose = filedialog.askdirectory if folder else filedialog.askopenfilename
        path = self._prompt(choose, title="新しい作業の対象を選ぶ")
        if path:
            self.capture(Path(path))

    def drop(self, path: Path):
        if modal(self.root):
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
            self.feedback("処理が終わり次第、新しい作業を保存します。")
            return
        board, intent = self.board, uuid4().hex
        self._saving_capture = text, path

        def saved(task):
            self._saving_capture = None
            if self.memo.get() == text:
                self.memo.delete(0, "end")
            self.completed = False
            self._reset_search()
            self._keep_typed()
            self._offer_undo((task, text))
            self.refresh(task.id, "新しい作業を保存しました。「再開する」か Alt + R で続きに戻れます。")

        def failed(reason):
            self._saving_capture = None
            self.feedback("保存できませんでした。 " + reason, error=True)

        self._run(lambda: board.create(text, path=path, task_id=intent), saved, failure=failed)

    def switch(self, done):
        if not self._wait_for_read(lambda: self.switch(done)):
            self.completed = done
            self._reset_search()
            self.refresh("")

    def _reset_search(self):
        self._query = ""
        self._filter = ""
        self.find_entry.delete(0, "end")

    def filter_by(self, kind):
        if self._wait_for_read(lambda: self.filter_by(kind)):
            return
        previous = self._filter
        self._reset_search()
        self.completed = False
        self._filter = "" if previous == kind else kind
        self.refresh("")

    def clear_search(self):
        if not self._wait_for_read(self.clear_search):
            self._reset_search()
            self.refresh("")

    def find_work(self):
        if not self._wait_for_read(self.find_work):
            self._query = self.find_entry.get().strip().casefold()
            self.refresh("")

    def refresh(self, selected_id=None, message="", *, focus_next=False, automatic=False, focus=""):
        if self._wait_for_read(lambda: self.refresh(selected_id, message, focus_next=focus_next, focus=focus)):
            return
        self._reload_pending = False
        self._auto_read = automatic
        board = self.board
        if selected_id is None and self.selected:
            selected_id = self.selected.id
        show_done = self.completed
        query = self._query
        kind = self._filter

        def read():
            tasks = board.tasks()
            view = snapshot(board, home_tasks=tasks)
            returns = work_return.load(board)
            group = [
                t for t in tasks if _matches(t, query)
                and (view.matches_filter(t, kind) if kind else (t.status == "done") == show_done)
            ]
            group = work_return.due_first(group, work_return.due(returns, board.now()))
            selected = next((t for t in group if t.id == selected_id), group[0] if group else None)
            steps = previous_steps(board, selected, changed=view.state(selected) not in CURRENT) if selected else ()
            suggestions = suggestion_count(board, selected) if selected else 0
            return view, group, selected, steps, suggestions, returns

        def display(data):
            self._auto_read = False
            action, self._after_read = self._after_read, None
            if action:
                view, _, selected, *_ = data
                same = selected == self.selected
                if same and selected:
                    same = (
                        view.state(selected) == self.view.state(selected)
                        and view.versions.get(selected.id) == self.view.versions.get(selected.id)
                    )
                if same and not self._read_failed:
                    # Keep captured controls alive through the callback, including
                    # any text typed while the read was in progress.
                    self._reload_pending |= view != self.view
                    self.feedback("対象を確認しました。")
                    action()
                    return
                self.feedback(
                    "作業またはファイルが更新されたため保存していません。表示された内容を確認してやり直してください。",
                    error=True,
                )
            if (
                automatic and not self._read_failed and data[0] == getattr(self, "view", None)
                and data[3:] == (self.step_options, self.suggestion_count, self._returns)
            ):
                return
            self._read_failed = False
            for field, notes in (("check_entry", self._check_notes), ("pause_entry", self._pause_notes)):
                widget = getattr(self, field, None)
                if widget is not None and widget.winfo_exists():
                    notes[self._load_id] = widget.get()
            self.view, self._group, self.selected, self.step_options, self.suggestion_count, self._returns = data
            self.tasks = self.view.tasks
            self._listed = True
            self._due = work_return.due(self._returns, board.now())
            if self._announced is None:
                # Already on top of the list the user is looking at.
                self._announced = self._due
                self._watch_returns()
            self._show_hint()
            self._show_counts()
            self._show_filters()
            for key, btn in self.draft_buttons.items():
                enabled = self.selected or (key == "daily" and self.tasks)
                btn.configure(state="normal" if enabled else "disabled")
            self._show_list(self._group)
            self.right.reset()
            if self.selected:
                self._show_task(self.selected, self.view.state(self.selected))
                if focus_next:
                    self._focus_next()
                elif focus:
                    self._focus_input(focus)
            else:
                panel = frame(self.right.body, padx=px(28), pady=px(32))
                panel.pack(fill="x")
                if query or kind:
                    label(panel, "条件に合う作業がありません。", bold=True, size=14).pack(anchor="w")
                    label(
                        panel,
                        "別の条件を選ぶか、「全件」で絞り込みを解除できます。",
                        fg=SOFT,
                        wraplength=px(410),
                    ).pack(anchor="w", pady=px(12))
                    button(panel, "すべての作業に戻る", self.clear_search).pack(anchor="w")
                elif show_done:
                    label(panel, "完了した作業はまだありません。", bold=True, size=14).pack(anchor="w")
                    label(panel, "「中断・作業中」から戻りたい仕事を選べます。", fg=SOFT).pack(
                        anchor="w", pady=px(12)
                    )
                else:
                    label(
                        panel,
                        "次に開くファイルか、一行メモを残しましょう。",
                        bold=True,
                        size=14,
                        wraplength=px(450),
                    ).pack(anchor="w")
                    label(
                        panel,
                        "たとえば「見積書の合計をチェック」と上の欄に入れて Enter。\n"
                        "戻ったら「このメモを確認する」で、同じ一行に結果を付けられます。",
                        fg=SOFT,
                        size=11,
                        wraplength=px(460),
                    ).pack(anchor="w", pady=px(14))
                    if not self.sample:
                        button(panel, "従来の日誌・案件履歴を開く", self.show_details).pack(
                            anchor="w", pady=px(10)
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
            if not automatic or not self._status_error:
                self.feedback(message or hint)

        def failed(reason):
            self._auto_read = False
            self._read_failed = True
            stopped = "待機中の操作は保存していません。 " if self._after_read else ""
            self._after_read = None
            self.feedback(
                (message + "　" if message else "") + stopped + "一覧を更新できません。 " + reason, error=True
            )

        self._run(
            read, display, failure=failed,
            waiting=None if automatic else "作業と対象ファイルを確認しています…",
        )

    def _watch_returns(self):
        """Move jobs whose time has come to the top and say so once. Never touches the typed fields."""
        if self._return_timer is not None:
            self.root.after_cancel(self._return_timer)
        self._return_timer = self.root.after(_RETURN_CHECK_MS, self._watch_returns)
        if not self.board or not self._listed:
            return
        now_due = work_return.due(self._returns, self.board.now())
        if now_due != self._due:
            self._due = now_due
            self._group = work_return.due_first(self._group, now_due)
            self._show_list(self._group)
            if self.selected and self.selected.id in now_due:
                self._show_return(self.selected)
        news = [t for t in self.tasks if t.id in now_due and self._announced.get(t.id) != now_due[t.id]]
        self._announced = now_due
        if news:
            self.announce(news)

    def expect_return(self, task: Task, at: datetime):
        """Watch a time saved outside the list. Behind the journal or an editor the list is not read again."""
        if all(known.id != task.id for known in self.tasks):
            self.tasks = (*self.tasks, task)
        self._returns = {**self._returns, task.id: at}

    def announce(self, tasks: list[Task]):
        rest = f"　ほか{len(tasks) - 1}件" if len(tasks) > 1 else ""
        self.feedback(f"戻る時刻です。「{_short(tasks[0].title, 40)}」{rest}")
        if self.link:
            self.link.announce(tasks)

    def _set_return(self, task: Task, at: datetime | None):
        if self._wait_for_read(lambda: self._set_return(task, at)):
            return
        board = self.board
        message = "戻る時刻を取り消しました。"
        if at:
            kept = self.link and self.link.choice.resident
            limit = "窓を閉じていても通知します。" if kept else "通知はアプリを開いている間だけです。"
            message = f"{work_return.describe(at, board.now().date())}に知らせます。{limit}"
        self._run(
            lambda: work_return.choose(board, task, at),
            lambda _: self.refresh(task.id, message, focus="return_button"),
            failure=lambda reason: self.feedback("保存できませんでした。 " + reason, error=True),
        )

    def pick_return(self, task: Task):
        if not self._wait_for_read(lambda: self.pick_return(task)):
            self.return_picker = ReturnPicker(self, task)

    def _show_return(self, task: Task):
        """One press after pausing. Leaving it alone costs nothing."""
        row = self.return_row
        clear(row)
        at = self._returns.get(task.id)
        waiting = task.id in self._due
        text = "戻る時刻"
        if at:
            when = work_return.describe(at, self.board.now().date())
            text = f"戻る時刻です　{when}" if waiting else f"戻る時刻　{when}"
        row.configure(bg=WARM if waiting else BASE)
        actions = frame(row, row.cget("bg"))
        actions.pack(side="right")
        self.return_buttons = {}
        offers = [("取り消す", lambda: self._set_return(task, None))] if at else []
        offers.append(("変更…" if at and not waiting else "日時を指定…", lambda: self.pick_return(task)))
        if not at or waiting:
            # The button may be pressed long after it was drawn, so the time is worked out on the press.
            offers.extend(
                (name, lambda i=i: self._set_return(task, work_return.presets(self.board.now())[i][1]))
                for i, (name, _) in reversed(list(enumerate(work_return.presets(self.board.now()))))
            )
        for name, command in offers:
            control = button(actions, name, command, kind="outline", padx=px(7), pady=px(2))
            control.pack(side="right", padx=(px(4), 0))
            self.return_buttons[name] = self.right.watch(control, row)
        self.return_button = control
        label(row, text, fg=ALERT if waiting else SOFT, bold=waiting, wraplength=px(200)).pack(side="left")

    def _show_counts(self):
        confirmed, issues = self.view.today_counts
        self.summary.configure(text=f"今日の実績　確認済み {confirmed}　要調査 {issues}")
        active = sum(t.status != "done" for t in self.tasks)
        title = "未完了" if self._compact else "中断・作業中"
        self.current_tab.configure(
            text=f"{title}  {active}",
            fg=SOFT if self.completed else BRAND,
            font=(FONT, 11, "normal" if self.completed else "bold"),
        )
        self.done_tab.configure(
            text=f"完了  {len(self.tasks) - active}",
            fg=BRAND if self.completed else SOFT,
            font=(FONT, 10, "bold" if self.completed else "normal"),
        )

    def _show_filters(self):
        pending, issues, earlier, files = self.view.remaining()
        names = {
            "pending": f"未確認 {pending}",
            "investigate": f"要調査 {issues}" + (f"（前日まで {earlier}）" if earlier else ""),
            "file": f"ファイル {files}" if self._compact else f"ファイル再確認 {files}",
        }
        for kind, control in self.filter_buttons.items():
            chosen = kind == self._filter
            control.configure(
                text=(("● " if self._compact else "解除  ") if chosen else "") + names[kind],
                font=(FONT, 9 if self._compact else 10),
                padx=px(4) if self._compact else px(8),
                fg=PAPER if chosen else (ALERT if kind == "investigate" and issues else BRAND),
                bg=BRAND if chosen else PAPER,
            )

    def _show_list(self, group):
        self.list.reset()
        # Building several thousand Tk widgets on every save blocks the whole window.
        # Search the complete group, but only build the page containing the selection.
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
            label(self.list.body, "該当する作業はありません", fg=SOFT).pack(anchor="w", padx=px(8), pady=px(12))
        selected_row = None
        for task in visible:
            chosen = task == self.selected
            item = frame(self.list.body, BRAND if chosen else LINE)
            item.pack(fill="x", pady=(0, px(7)))
            if chosen:
                selected_row = item
            bg = MINT if chosen else PAPER
            face = frame(item, bg, padx=px(10), pady=px(8))
            face.pack(fill="both", expand=True, padx=(px(4) if chosen else 1, 1), pady=1)
            meta = task.project or "案件未指定"
            label(face, f"{_short(meta, 12)}    {task.updated_at:%m/%d %H:%M}", fg=SOFT, size=9).pack(
                anchor="w"
            )
            label(face, _short(task.title, 18), bold=True, size=11, wraplength=px(206)).pack(anchor="w", pady=px(3))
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
            at = self._returns.get(task.id)
            if at:
                waiting = task.id in self._due
                when = work_return.describe(at, self.board.now().date())
                label(
                    face, "戻る時刻です" if waiting else f"戻る時刻　{when}",
                    fg=ALERT if waiting else SOFT, bold=waiting, size=9,
                ).pack(anchor="w")
            left = self._remaining(self.view.checks(task))
            upcoming = left.label if left else task.next_step
            if upcoming and task.status != "done":
                label(face, _short(upcoming, 32), fg=SOFT, wraplength=px(196), size=9).pack(anchor="w")
            if task.target:
                target = Path(task.target)
                folder = (
                    "サンプル"
                    if self.sample and target.parent == Path(self.sample.name)
                    else target.parent.name
                )
                label(face, _short(folder + " / " + target.name, 25), fg=SOFT, size=9, wraplength=px(196)).pack(
                    anchor="w"
                )
            face.bind("<Configure>", self._wrap_details)
            face.configure(takefocus=True, highlightthickness=1, highlightbackground=bg, highlightcolor=BRAND)
            select = lambda e, key=task.id: self.refresh(key)
            for element in (face, *face.winfo_children()):
                element.configure(cursor="hand2")
                element.bind("<Button-1>", select)
            face.bind("<Return>", select)
            face.bind("<space>", select)
            self.list.watch(face, item)
        if selected_row:
            self.list.update_idletasks()
            self.list.reveal(selected_row)

    def change(self, fn, message, *, win=None, on_saved=None):
        if self._wait_for_read(lambda: self.change(fn, message, win=win, on_saved=on_saved)):
            return

        restore = lock_editor(win) if win else None

        def saved(task):
            self._offer_undo(None)
            if win and win.winfo_exists():
                win.destroy()
            if on_saved:
                on_saved()
            self._keep_typed()
            self.completed = task.status == "done"
            if not _matches(task, self._query) or (
                self._filter and (self._filter == "file" or not self.view.matches_filter(task, self._filter))
            ):
                self._reset_search()
            self.refresh(
                task.id, message,
                focus_next=task.event in ("resume", "judge", "correct", "recheck", "reset", "observe", "steps"),
            )

        def failed(reason):
            if restore:
                restore()
            self.feedback("保存できませんでした。 " + reason, error=True)
            if win and win.winfo_exists():
                messagebox.showerror("保存できませんでした", reason, parent=win)

        self._run(fn, saved, failure=failed)

    def _show_task(self, task, state):
        self._load_id = task.id
        board = self.board
        panel = frame(self.right.body, padx=px(16), pady=px(11))
        panel.pack(fill="x")
        head = frame(panel)
        head.pack(fill="x")
        project = task.project or "案件未指定"
        status = {"paused": "中断", "active": "作業中", "done": "完了"}[task.status]
        when = task.paused_at if task.status == "paused" else task.updated_at
        self.edit_button = button(head, "編集", lambda: self.edit(task), kind="quiet", pady=px(2))
        self.edit_button.pack(side="right")
        label(head, f"{_short(project, 18)}　・　{status}　{when:%m/%d %H:%M}", fg=SOFT).pack(side="left")
        row = frame(panel)
        row.pack(fill="x", pady=(px(2), px(7)))
        if task.status == "done":
            action, command = "作業に戻す", lambda: self.change(lambda: board.reopen(task), "中断・作業中に戻しました。")
        elif task.status == "paused":
            action, command = "再開する", lambda: self.change(lambda: board.resume(task), "同じ作業を再開しました。")
        else:
            action, command = "この作業を中断", lambda: self._pause(task)
        title_row = row
        if task.status == "active":
            row = frame(panel, MINT, padx=px(7), pady=px(6))
            row.pack(fill="x", pady=(0, px(6)))
            label(row, "次にすること（任意）", fg=BRAND, size=10).pack(side="left")
            self.pause_entry = entry(row, self._pause_notes.get(task.id, ""), width=4)
            self.pause_entry.pack(side="left", fill="x", expand=True, ipady=px(3), padx=(px(4), 0))
            self.pause_entry.bind("<Return>", lambda e: self._pause(task))
            self.right.watch(self.pause_entry, row)
        self.resume_button = button(row, action, command, kind="primary", padx=px(12))
        self.resume_button.pack(side="right", padx=(px(6), 0))
        title = label(title_row, task.title, bold=True, size=15, wraplength=px(350))
        title.pack(side="left", fill="x", expand=True)
        title.bind("<Configure>", lambda e: title.configure(wraplength=max(100, e.width - 3)))
        if task.status == "paused":
            self.return_row = frame(panel, BASE, padx=px(8), pady=px(4))
            self.return_row.pack(fill="x", pady=(0, px(6)))
            self._show_return(task)
        self._file(panel, task, state)
        chosen = {s.check_id: s.instruction for s in self.step_options if s.selected}
        if self.step_options:
            previous = frame(panel, BASE, padx=px(8), pady=px(4))
            previous.pack(fill="x", pady=(px(3), 0))
            self.steps_button = button(
                previous, "手順を選ぶ" if state in CURRENT else "手順を見る",
                lambda: self._show_steps(task, state), kind="outline", padx=px(8),
            )
            self.steps_button.pack(side="right")
            label(previous, f"前の版で予定していた手順　{len(self.step_options)}件", fg=BRAND, wraplength=px(310)).pack(
                side="left", fill="x", expand=True
            )
        facts = frame(panel)
        facts.pack(fill="x", pady=(px(6), px(4)))
        checks = self.view.checks(task)
        upcoming = self._remaining(checks)
        for i, (name, value) in enumerate(
            (
                ("次の一手", task.next_step),
                ("進み具合", task.progress),
                ("AIの報告", task.ai_report),
            )
        ):
            if value:
                label(facts, name, fg=BRAND if i == 0 else SOFT, bold=True).grid(
                    row=i, column=0, padx=(0, px(14)), pady=px(3), sticky="nw"
                )
                label(facts, _short(value, 110), bold=i == 0, wraplength=px(405)).grid(
                    row=i, column=1, pady=px(3), sticky="w"
                )
        facts.columnconfigure(1, weight=1)
        facts.bind("<Configure>", self._wrap_facts)
        frame(panel, LINE, height=1).pack(fill="x", pady=(px(7), px(10)))
        caption = frame(panel)
        caption.pack(fill="x")
        confirmed = sum(c.state == "confirmed" for c in checks)
        count = f"　{confirmed} / {len(checks)} 件確認済み" if checks else ""
        if task.status != "done":
            offer = f"確認例・候補（{self.suggestion_count}）" if self.suggestion_count else "確認例・候補"
            self.suggestions_button = button(
                caption, offer, lambda: self.show_suggestions(task),
                kind="plain" if self.suggestion_count else "quiet", padx=px(7), pady=px(3),
            )
            self.suggestions_button.pack(side="right")
        label(caption, "本人の確認" + count, bold=True, size=11, wraplength=px(270)).pack(side="left")
        self.check_buttons = {}
        self.correction_buttons = {}
        self.recheck_buttons = {}
        self.check_rows = {}
        if not checks and task.status != "done" and state in CURRENT:
            direct = frame(panel)
            direct.pack(fill="x", pady=(px(7), 1))
            self.memo_check_button = button(
                direct, "このメモを確認する", lambda: self.check_result(task, None), kind="primary"
            )
            self.memo_check_button.pack(side="left")
            label(direct, "メモのまま残すこともできます。", fg=SOFT, size=9, wraplength=px(220)).pack(
                side="left", padx=px(9)
            )
        for check in sorted(checks, key=lambda c: c.state == "confirmed"):
            line = frame(panel, pady=px(3))
            line.pack(fill="x", pady=(px(4), 0))
            self.check_rows[check.id] = line
            kind = check.state
            tint, ink = {"pending": (BASE, SOFT), "investigate": (WARM, ALERT), "confirmed": (MINT, BRAND)}[
                kind
            ]
            chip = frame(line, tint, padx=px(6), pady=px(3))
            chip.pack(side="left", anchor="n", pady=px(2))
            label(chip, VERDICTS[kind], fg=ink, bold=True, size=9, width=7, anchor="center").pack()
            if task.status != "done" and state in CURRENT:
                actions = frame(line)
                actions.pack(side="right", anchor="n")
                if kind == "pending":
                    review = button(
                        actions, "結果を記録", lambda c=check: self.check_result(task, c),
                        kind="primary" if check == upcoming else "plain", padx=px(10), pady=px(3),
                    )
                    review.pack(anchor="e")
                    self.check_buttons[check.id] = review
                else:
                    follow = button(
                        actions, "調査結果を記録" if kind == "investigate" else "今日、再確認した",
                        lambda c=check: self.check_result(task, c, recheck=True),
                        kind="primary" if check == upcoming else "plain", padx=px(7), pady=px(3),
                    )
                    follow.pack(anchor="e")
                    self.recheck_buttons[check.id] = follow
                    correct = button(
                        actions, "記録を訂正", lambda c=check: self.check_result(task, c),
                        kind="quiet", padx=px(7), pady=px(2),
                    )
                    correct.pack(anchor="e")
                    self.correction_buttons[check.id] = correct
                    self.check_buttons[check.id] = follow if kind == "investigate" else correct
                for action in actions.winfo_children():
                    self.right.watch(action, line)
            detail = frame(line)
            detail.pack(side="left", padx=px(8), fill="x", expand=True, anchor="n")
            label(detail, check.label, wraplength=px(270), bold=kind != "confirmed", pady=px(3)).pack(anchor="w")
            if check.follow_up:
                label(detail, "次に　" + _short(check.follow_up, 85), fg=BRAND, wraplength=px(265)).pack(anchor="w")
            if check.id in chosen:
                label(detail, "手順　" + _short(chosen[check.id], 85), fg=BRAND, wraplength=px(265)).pack(anchor="w")
            if check.observed:
                label(detail, "観測　" + _short(check.observed, 68), fg=SOFT, size=9, wraplength=px(265)).pack(
                    anchor="w"
                )
            if check.result and check.result != check.observed:
                label(detail, "判定　" + _short(check.result, 68), fg=ink, size=9, wraplength=px(265)).pack(
                    anchor="w"
                )
            if check.checked_at:
                label(detail, "確認日　" + check.checked_at[:10], fg=SOFT, size=9).pack(anchor="w")
            detail.bind("<Configure>", self._wrap_details)
        if task.status != "done":
            controls = frame(panel)
            controls.pack(fill="x", pady=(px(9), px(5)))
            self.check_entry = entry(controls, self._check_notes.get(task.id, ""))
            self.check_entry.pack(side="left", fill="x", expand=True, ipady=px(4))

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
            self.add_button.pack(side="right", padx=(px(7), 0))
            self.complete_button = button(panel, "作業を完了", lambda: self.finish(task), kind="quiet")
            self.complete_button.pack(anchor="e", pady=(px(4), 0))
        self._watch_controls(panel)

    @staticmethod
    def _wrap_details(event):
        for child in event.widget.winfo_children():
            child.configure(wraplength=max(90, event.width - dots(child, 24)))

    @staticmethod
    def _wrap_facts(event):
        for child in event.widget.grid_slaves(column=1):
            child.configure(wraplength=max(100, event.width - dots(child, 140)))

    def _watch_controls(self, parent):
        for child in parent.winfo_children():
            if child.winfo_class() in ("Button", "TEntry"):
                if not child.bind("<FocusIn>"):
                    self.right.watch(child)
            else:
                self._watch_controls(child)

    def _pause(self, task):
        value = self.pause_entry.get()
        board = self.board

        def clear_saved():
            if self.pause_entry.get() == value:
                self.pause_entry.delete(0, "end")

        self.change(
            lambda: board.pause(task, next_step=value),
            f"「{_short(task.title, 26)}」を中断しました。次回もこの作業から再開できます。",
            on_saved=clear_saved,
        )

    def _remaining(self, checks):
        order = ("investigate", "pending") if self._filter == "investigate" else ("pending", "investigate")
        return next((c for state in order for c in checks if c.state == state), None)

    def _focus_next(self):
        task = self.selected
        if self.view.state(task) not in CURRENT:
            target = self.version_button if self.view.state(task) == "changed" else self.attach_button
        elif not task.checks:
            target = self.memo_check_button
        else:
            remaining = self._remaining(task.checks)
            target = self.check_buttons[remaining.id] if remaining else self.complete_button
        target.focus_set()
        row = next(
            (self.check_rows[key] for key, btn in self.check_buttons.items() if btn == target), target
        )
        self.right.after_idle(self.right.reveal, row)

    def finish(self, task):
        if task != self.selected or self._wait_for_read(lambda: self.finish(task)):
            return
        if self.view.state(task) not in CURRENT:
            self._focus_next()
            self.feedback("対象の版を確認してください。ファイルを指定し直すと、確認を始められます。", error=True)
            return
        if any(c.state != "confirmed" for c in task.checks):
            self._focus_next()
            next_step = "結果を記録" if self._remaining(task.checks).state == "pending" else "調査結果を記録"
            self.feedback(f"未確認または要調査の項目が残っています。「{next_step}」から確認してください。", error=True)
            return
        board = self.board
        if self._prompt(
            messagebox.askyesno,
            title="作業を完了",
            message=f"「{task.title}」を完了に移しますか？\n完了の一覧から戻せます。",
        ):
            self.change(lambda: board.complete(task), "完了に移しました。")

    def check_result(self, task, check, *, recheck=False):
        if not self._wait_for_read(lambda: self.check_result(task, check, recheck=recheck)):
            self.editor = CheckEditor(self, task, check, recheck=recheck)

    def _show_steps(self, task, state):
        if not self._wait_for_read(lambda: self._show_steps(task, state)):
            self.step_picker = StepPicker(self, task, read_only=state not in CURRENT)

    def show_review(self):
        from .work_review import ReviewWindow

        if not self._wait_for_read(self.show_review):
            self.review = ReviewWindow(self)

    def show_suggestions(self, task):
        from .work_suggestion_ui import show_suggestions

        if not self._wait_for_read(lambda: self.show_suggestions(task)):
            show_suggestions(self, task)

    def show_draft(self, key):
        if not self.tasks or self._wait_for_read(lambda: self.show_draft(key)):
            return
        task = self.selected or self.tasks[0]
        board = self.board

        def show(drafts):
            self.drafts = DraftEditor(self, task, drafts, key)
            self.feedback("下書きを作成しました。編集してからコピーできます。")

        self._run(lambda: make_drafts(board, task), show, waiting="確認結果から下書きを作成しています…")

    def _file(self, panel, task: Task, state: str):
        board = self.board
        invalid = state not in ("none", "current")
        strip = frame(panel, WARM if invalid else BASE, padx=px(9), pady=px(8))
        strip.pack(fill="x")
        messages = {
            "missing": "対象が見つかりません。移動先を指定してください。",
            "changed": "保存後にファイルが変更されました。確認結果は以前の版のものです。",
            "unavailable": "読み取れません。ローカルの対象を指定し直してください。",
        }
        if invalid:
            self.file_message = label(strip, messages[state], fg=ALERT, bold=True, wraplength=px(430))
            self.file_message.pack(anchor="w", pady=(0, px(6)))
        line = frame(strip, strip.cget("bg"))
        line.pack(fill="x")
        line.columnconfigure(0, weight=1)
        folder = task.stamp.startswith("dir:")
        if folder:
            label(
                strip,
                "作業フォルダーだけを照合します。中のファイルの変更は検出しません。",
                fg=SOFT,
                wraplength=px(430),
                size=9,
            ).pack(anchor="w", pady=(0, px(5)))
        if task.target:
            name = button(
                line,
                _short(Path(task.target).name, 18),
                lambda: messagebox.showinfo("対象の場所（手元のみ）", task.target, parent=self.root),
                kind="quiet",
                padx=px(3),
                wraplength=px(140),
            )
        else:
            name = label(line, "対象はあとから追加できます", fg=SOFT, size=9)
        name.grid(row=0, column=0, sticky="w")
        actions = frame(line, strip.cget("bg"))
        actions.grid(row=0, column=1, sticky="e")

        def fit(event):
            stacked = event.width < name.winfo_reqwidth() + actions.winfo_reqwidth() + dots(line, 6)
            actions.grid_configure(row=int(stacked), column=0 if stacked else 1, pady=(px(4) if stacked else 0, 0))

        line.bind("<Configure>", fit)
        self.folder_button = button(
            actions, "フォルダー", lambda: self.choose_target(task, folder=True), kind="quiet", padx=px(5)
        )
        self.folder_button.pack(side="right")
        self.attach_button = button(
            actions,
            "ファイル再指定" if task.target else "ファイルを追加",
            lambda: self.choose_target(task),
            kind="quiet",
            padx=px(6),
        )
        self.attach_button.pack(side="right")
        if state == "current":
            self.open_button = button(
                actions,
                "開く" if folder else "ファイルを開く",
                lambda: self._run(
                    lambda: board.open(task),
                    lambda _: self.feedback("既定のアプリに開く操作を依頼しました。"),
                    waiting="対象を再確認しています…",
                ),
                kind="outline",
                padx=px(10),
            )
            self.open_button.pack(side="right")
        elif state == "changed":
            stamp = self.view.versions[task.id]
            self.version_button = button(
                actions, "この版で確認", lambda: self.attach(task, Path(task.target), stamp), kind="warn", padx=px(8)
            )
            self.version_button.pack(side="right")

    def choose_target(self, task, folder=False):
        if self._wait_for_read(lambda: self.choose_target(task, folder)):
            return
        pick = filedialog.askdirectory if folder else filedialog.askopenfilename
        path = self._prompt(pick, title="この作業で確認する対象を選ぶ")
        if path:
            target = Path(path)
            self._run(
                lambda: work_files.fingerprint(target),
                lambda stamp: self.attach(task, target, stamp),
                waiting="対象の版を確認しています…",
                failure=lambda reason: self.feedback("保存できませんでした。 " + reason, error=True),
            )

    def attach(self, task, path, stamp):
        if task != self.selected or self._wait_for_read(lambda: self.attach(task, path, stamp)):
            return
        board = self.board
        if any(c.checked_at or c.observed for c in task.checks) and not self._prompt(
            messagebox.askyesno,
            title="確認する対象を変更",
            message=f"「{path.name}」に切り替えますか？\n対象や版が変わると、判定をすべて未確認に戻します。\n"
            "以前の観測メモと結果は履歴に残ります。",
        ):
            return
        self.change(
            lambda: board.attach(task, path, expected_stamp=stamp),
            "対象を保存しました。新しい版では項目を改めて確認してください。",
        )

    def delete(self, task: Task, win):
        if self.busy or not messagebox.askyesno(
            "作業を削除",
            f"「{_short(task.title, 40)}」と、この作業の確認結果・履歴をすべて削除しますか？\n"
            "元に戻せません。残しておくなら「作業を完了」を使ってください。\n\n"
            "対象のファイル、日誌に反映した文、「次回に残す」で登録した候補は消えません。",
            default="no",
            icon="warning",
            parent=win,
        ):
            return
        board = self.board
        restore = lock_editor(win)

        def deleted(_):
            win.destroy()
            self._forget(task, "作業と履歴を削除しました。")

        def failed(reason):
            restore()
            self.feedback("削除できませんでした。 " + reason, error=True)
            messagebox.showerror("削除できませんでした", reason, parent=win)

        self._run(lambda: board.delete(task), deleted, failure=failed, waiting="削除しています…")

    def edit(self, task: Task):
        if self._wait_for_read(lambda: self.edit(task)):
            return
        win = dialog(self.root, "作業を編集")
        form = frame(win, padx=px(22), pady=px(18))
        form.grid(sticky="nsew")
        form.columnconfigure(1, weight=1)
        label(form, "作業の続き", bold=True, size=16).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, px(14))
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
            label(form, name).grid(row=i, column=0, sticky="w", padx=(0, px(14)))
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
            field.grid(row=i, column=1, sticky="ew", pady=px(6), ipady=px(4))
        label(
            form,
            "作業名以外は任意です。AIの報告と本人の確認結果は分けて保存します。",
            fg=SOFT,
            wraplength=px(450),
        ).grid(row=6, column=0, columnspan=2, sticky="w", pady=px(10))

        def save():
            values = {name: field.get() for name, field in self.fields.items()}
            self.change(lambda: self.board.edit(task, **values), "作業の内容を保存しました。", win=win)

        self.delete_button = button(form, "この作業を削除…", lambda: self.delete(task, win), kind="quiet")
        self.delete_button.grid(row=7, column=0, sticky="w", pady=(px(10), 0))
        self.dialog_save = button(form, "変更を保存", save, kind="primary")
        self.dialog_save.grid(row=7, column=1, sticky="e", pady=(px(10), 0))
        win.bind("<Return>", lambda e: save())
        self.fields["title"].focus_set()
