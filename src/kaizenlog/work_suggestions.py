"""Local, opt-in check suggestions. Only an approved question is reusable."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from unicodedata import normalize
from uuid import uuid4

from .work_drafts import _cleaner
from .workspace import Board, Conflict, Task, _text, check_key

TEMPLATES = {
    "CSV・Excel": (
        "氏名に文字化けがないか",
        "会員番号の先頭ゼロが残るか",
        "日付が元データどおりか",
        "件数が元データと一致するか",
    ),
    "見積書": ("単価が原票どおりか", "数量が原票どおりか", "値引き後の合計が原票どおりか"),
}
PROJECT = "project"
_MASK = "［非表示］"
_CHANGED = "候補が更新されました。画面を閉じ、もう一度「確認例・候補」から選んでください。"
_SPECIFIC = re.compile(
    r"\d|\.[a-z]{1,8}(?![a-z])|株式会社|有限会社|合同会社|\([株有同]\)"
    r"|\S(?:(?<!仕)様|さん|殿|氏(?!名))|[一-龥]{1,4}\s+[一-龥]{1,4}(?=の|が|$)"
)


@dataclass(frozen=True, slots=True)
class Suggestion:
    id: str
    scope: str
    label: str
    revision: int
    paused: bool
    skipped: bool
    source: bool

    def available(self, task: Task) -> bool:
        return (
            not (self.paused or self.skipped or self.source)
            and self.label != _MASK
            and not any(check_key(c.label) == check_key(self.label) for c in task.checks)
        )


def _scope_key(task: Task, scope: str) -> str:
    if scope == PROJECT:
        if not task.project:
            raise ValueError("「編集」で案件名を付けるか、作業種別を選んでください。")
        return task.project
    if scope not in TEMPLATES:
        raise ValueError("作業種別を選び直してください。")
    return ""


def _private(text: str, clean) -> bool:
    folded = normalize("NFKC", text).casefold()
    return (
        not check_key(text)
        or _MASK in text
        or clean(text) != text
        or clean(folded) != folded
        or bool(_SPECIFIC.search(folded))
    )


def _safe_label(board: Board, task: Task, label: str) -> str:
    """Reject recognizable values, including the user's own redaction rules."""
    text = _text(label, 240, required=True)
    key = check_key(text)
    names = (check_key(Path(task.target).name), check_key(task.project))
    evidence = (s for c in task.checks for s in (c.observed, c.result, c.request, c.follow_up))
    if (
        _private(text, _cleaner(board))
        or any(name and name in key for name in names)
        or key == check_key(task.ai_report)
        or any(key == check_key(s) for s in evidence if s)
    ):
        raise ValueError("実際の値・名前・ファイル名を省いてください。例「先頭ゼロが残るか」")
    return text


def _ensure_schema(db: sqlite3.Connection) -> None:
    # Keep both DDL statements inside Board's transaction. executescript would
    # commit first. An interrupted registration must leave even the old schema intact.
    db.execute("""CREATE TABLE IF NOT EXISTS work_suggestions (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, scope_key TEXT NOT NULL,
        label TEXT NOT NULL, origin TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
        paused INTEGER NOT NULL DEFAULT 0 CHECK (paused IN (0,1)),
        UNIQUE (scope, scope_key, label)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS work_suggestion_skips (
        suggestion_id TEXT NOT NULL, task_id TEXT NOT NULL,
        PRIMARY KEY (suggestion_id, task_id)
    )""")


def _load(db: sqlite3.Connection, board: Board, task: Task, scope: str) -> tuple[Suggestion, ...]:
    if scope == PROJECT and not task.project:
        return ()
    key = _scope_key(task, scope)
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='work_suggestions'"
    ).fetchone():
        return ()
    rows = db.execute(
        """SELECT id, label, revision, paused, origin = ?, s.task_id IS NOT NULL
           FROM work_suggestions q LEFT JOIN work_suggestion_skips s
           ON q.id = s.suggestion_id AND s.task_id = ?
           WHERE q.scope = ? AND q.scope_key = ? ORDER BY q.rowid DESC""",
        (task.id, task.id, scope, key),
    )
    clean = _cleaner(board)
    items = []
    for uid, label, revision, paused, source, skipped in rows:
        if not isinstance(label, str) or not isinstance(uid, str) or not isinstance(revision, int):
            raise TypeError("候補の形式を確認できません。「確認例」や通常の確認を利用できます。")
        safe = _MASK if _private(label, clean) else label
        items.append(Suggestion(uid, scope, safe, revision, bool(paused), bool(skipped), bool(source)))
    return tuple(items)


def choices(
    board: Board, task: Task, scope: str = PROJECT, *, manage: bool = False
) -> tuple[Suggestion, ...]:
    """A type is only read when explicitly selected; unnamed tasks share no project."""
    with board._connection() as db:
        board._assert_current(board._latest(db, task.id), task)
        items = _load(db, board, task, scope)
        return tuple(item for item in items if manage or item.available(task))


def suggestion_count(board: Board, task: Task) -> int:
    if not task.project or task.status == "done":
        return 0
    try:
        return len(choices(board, task))
    except (TypeError, ValueError, OSError, sqlite3.Error):
        # Optional counters are not allowed to block the home. Opening the
        # picker still checks the exact source and reports any storage error.
        return 0


def remember(board: Board, task: Task, check_id: str, scope: str, label: str) -> Suggestion:
    key = _scope_key(task, scope)
    if not any(c.id == check_id for c in task.checks):
        raise ValueError("この作業の確認項目を選んでください。")
    label = _safe_label(board, task, label)
    uid = uuid4().hex
    with board._connection(write=True) as db:
        board._assert_current(board._latest(db, task.id), task)
        _ensure_schema(db)
        if any(check_key(s.label) == check_key(label) for s in _load(db, board, task, scope)):
            raise ValueError("この候補は登録済みです。「候補の管理」で確認できます。")
        db.execute(
            "INSERT INTO work_suggestions (id,scope,scope_key,label,origin) VALUES (?,?,?,?,?)",
            (uid, scope, key, label, task.id),
        )
    return Suggestion(uid, scope, label, 1, False, False, True)


def manage(board: Board, task: Task, item: Suggestion, action: str) -> None:
    """'Not now' affects this task only. Pausing affects the chosen scope."""
    with board._connection(write=True) as db:
        board._assert_current(board._latest(db, task.id), task)
        if item not in _load(db, board, task, item.scope):
            raise Conflict(_CHANGED)
        if action == "skip" and item.available(task):
            db.execute("INSERT INTO work_suggestion_skips VALUES (?,?)", (item.id, task.id))
        elif action == "unskip" and item.skipped:
            db.execute(
                "DELETE FROM work_suggestion_skips WHERE suggestion_id=? AND task_id=?", (item.id, task.id)
            )
        elif (action == "resume" and item.paused) or (action == "pause" and not item.paused):
            db.execute(
                "UPDATE work_suggestions SET paused=?, revision=revision+1 WHERE id=?",
                (int(action == "pause"), item.id),
            )
        elif action == "remove":
            db.execute("DELETE FROM work_suggestion_skips WHERE suggestion_id=?", (item.id,))
            db.execute("DELETE FROM work_suggestions WHERE id=?", (item.id,))
        else:
            raise ValueError("候補の状態を確認して操作を選び直してください。")


def add_examples(board: Board, task: Task, labels: Iterable[str]) -> Task:
    selected = tuple(labels)
    if not selected or not set(selected).issubset(s for group in TEMPLATES.values() for s in group):
        raise ValueError("追加する確認例を選んでください。")
    return board.add_checks(task, selected)


def add_suggestions(board: Board, task: Task, selected: Iterable[Suggestion]) -> Task:
    selected = tuple(selected)
    if not selected:
        raise ValueError("追加する候補を選んでください。")

    def validate(db):
        current = _load(db, board, task, selected[0].scope)
        if any(item not in current or not item.available(task) for item in selected):
            raise Conflict(_CHANGED)

    return board.add_checks(task, [s.label for s in selected], validate=validate)
