"""Work the user moved on each day, offered for the daily report. Nothing enters unasked."""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from typing import Literal

from .workspace import _COLUMNS, Board, Task, _decode

NOTHING = "確認結果はありません。"
# Corrections and housekeeping must not make an old job look like today's work.
_MOVED = ("create", "resume", "pause", "attach", "steps", "add", "judge", "recheck", "observe", "complete")
_TABLE = "work_report_choices"

Key = tuple[str, str]


@dataclass(frozen=True, slots=True)
class WorkLine:
    task_id: str
    kind: Literal["work", "next"]
    source: str
    text: str
    masked: bool
    chosen: bool = False

    @property
    def key(self) -> Key:
        return self.task_id, self.kind


def _has_table(db: sqlite3.Connection) -> bool:
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (_TABLE,)).fetchone())


def work_lines(
    board: Board, tasks: Iterable[Task], clean: Callable[[str], str]
) -> dict[date, tuple[WorkLine, ...]]:
    """Use each day's last status and plan, but the current title of a job.

    A remembered choice covers only the wording it was made for. If the title or
    plan has changed since, the user has to pick the new wording again.
    """
    titles = {t.id: t.title for t in tasks}
    if not titles:
        return {}
    marks = ",".join("?" * len(_MOVED))
    with board._connection() as db:
        rows = db.execute(
            f"""SELECT {_COLUMNS} FROM events WHERE seq IN (
                SELECT MAX(seq) FROM events GROUP BY task_id, substr(at, 1, 10)
                HAVING SUM(event IN ({marks})) > 0
            ) ORDER BY seq""",
            _MOVED,
        )
        # A job registered after the caller's snapshot belongs to the next draft.
        moved = tuple(task for task in map(_decode, rows) if task.id in titles)
        picked = (
            set(db.execute(f"SELECT day, task_id, kind, source FROM {_TABLE}")) if _has_table(db) else set()
        )
    days: dict[date, list[WorkLine]] = {}
    for task in moved:
        day, title = task.updated_at.date(), titles[task.id]
        done = task.status == "done"
        entries = [("work", title, "完了" if done else "途中")]
        if task.next_step and not done:
            entries.append(("next", task.next_step, "次の予定"))
        for kind, source, heading in entries:
            shared = clean(source)
            ending = "" if shared.endswith(("。", "！", "!", "？", "?", ".")) else "。"
            days.setdefault(day, []).append(
                WorkLine(
                    task.id, kind, source, f"{heading}　{shared}{ending}", shared != source,
                    shared == source and (day.isoformat(), task.id, kind, source) in picked,
                )
            )
    return {day: tuple(lines) for day, lines in days.items()}


def compose(lines: Iterable[WorkLine], keys: Iterable[Key], checks: str) -> str:
    chosen = frozenset(keys)
    work = [line.text for line in lines if line.key in chosen and not line.masked]
    return "\n".join([*work, *([checks] if checks else [])]) or NOTHING


def revise(text: str, before: str, after: str) -> str:
    """Apply a changed selection to a draft without touching what the user wrote."""
    if text == before:
        return after
    old, new = before.split("\n"), after.split("\n")
    dropped, added = Counter(old) - Counter(new), Counter(new) - Counter(old)
    if after == NOTHING:
        added.clear()
    kept = []
    for line in text.split("\n"):
        if dropped[line]:
            dropped[line] -= 1
        else:
            kept.append(line)
    for i, line in enumerate(new):
        if not added[line]:
            continue
        added[line] -= 1
        earlier = [kept.index(s) for s in new[:i] if s in kept]
        kept.insert(max(earlier) + 1 if earlier else 0, line)
    return "\n".join(kept) or after


def remember(board: Board, day: date, lines: Iterable[WorkLine], keys: Iterable[Key]) -> None:
    """Replace one day's selection. A job erased in the meantime leaves nothing behind."""
    chosen = frozenset(keys)
    rows = [(day.isoformat(), s.task_id, s.kind, s.source) for s in lines if s.key in chosen and not s.masked]
    with board._connection(write=True) as db:
        if not rows and not _has_table(db):
            return
        db.execute(f"""CREATE TABLE IF NOT EXISTS {_TABLE} (
            day TEXT NOT NULL, task_id TEXT NOT NULL, kind TEXT NOT NULL, source TEXT NOT NULL,
            PRIMARY KEY (day, task_id, kind)
        )""")
        db.execute(f"DELETE FROM {_TABLE} WHERE day=?", (day.isoformat(),))
        db.executemany(
            f"INSERT INTO {_TABLE} SELECT ?1,?2,?3,?4 WHERE EXISTS (SELECT 1 FROM events WHERE task_id=?2)",
            rows,
        )
