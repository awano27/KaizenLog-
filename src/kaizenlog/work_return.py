"""When to come back to a paused job. A separate table, so RC6 can still read every job."""

from __future__ import annotations

import sqlite3
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, datetime, time, timedelta, timezone

from .workspace import Board, Task

_TABLE = "work_returns"
WEEKDAYS = "月火水木金土日"


def presets(now: datetime) -> tuple[tuple[str, datetime], ...]:
    hour = (now.astimezone(timezone.utc) + timedelta(hours=1)).astimezone(now.tzinfo)
    return (
        ("1時間後", hour.replace(second=0, microsecond=0)),
        ("明日 9:00", datetime.combine(now.date() + timedelta(days=1), time(9), now.tzinfo)),
    )


def parse(day: date, clock: str, now: datetime) -> datetime:
    try:
        hour, minute = unicodedata.normalize("NFKC", clock).strip().split(":")
        at = datetime.combine(day, time(int(hour), int(minute)), now.tzinfo)
    except ValueError as exc:
        raise ValueError("時刻は 9:30 のように入力してください。") from exc
    if at <= now:
        raise ValueError("今より後の日時を選んでください。")
    return at


def describe(at: datetime, today: date) -> str:
    days = (at.date() - today).days
    near = {-1: "昨日", 0: "今日", 1: "明日"}.get(days)
    day = near or f"{at.month}/{at.day}({WEEKDAYS[at.weekday()]})"
    return f"{day} {at.hour}:{at:%M}"


def _has_table(db: sqlite3.Connection) -> bool:
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (_TABLE,)).fetchone())


def load(board: Board) -> dict[str, datetime]:
    """Resuming or finishing a job ends its return time, whichever version recorded that."""
    if not board.path.exists() or board.path.stat().st_size == 0:
        return {}
    with board._connection() as db:
        if not _has_table(db):
            return {}
        rows = db.execute(f"""SELECT r.task_id, r.at FROM {_TABLE} r
            WHERE EXISTS (SELECT 1 FROM events e WHERE e.task_id=r.task_id)
            AND NOT EXISTS (SELECT 1 FROM events e WHERE e.task_id=r.task_id
                AND e.revision > r.revision AND e.event IN ('resume', 'complete'))""").fetchall()
    zone = board.now().tzinfo
    return {task_id: datetime.fromisoformat(at).astimezone(zone) for task_id, at in rows}


def choose(board: Board, task: Task, at: datetime | None) -> None:
    """Set the time to come back, or clear it with None. The job and its history stay as they are."""
    if at is not None:
        if task.status != "paused":
            raise ValueError("中断した作業にだけ、戻る時刻を付けられます。")
        if at <= board.now():
            raise ValueError("今より後の日時を選んでください。")
    with board._connection(write=True) as db:
        board._assert_current(board._latest(db, task.id), task)
        if at is None:
            if _has_table(db):
                db.execute(f"DELETE FROM {_TABLE} WHERE task_id=?", (task.id,))
            return
        db.execute(f"""CREATE TABLE IF NOT EXISTS {_TABLE} (
            task_id TEXT PRIMARY KEY, revision INTEGER NOT NULL, at TEXT NOT NULL
        )""")
        db.execute(
            f"INSERT OR REPLACE INTO {_TABLE} VALUES (?,?,?)", (task.id, task.revision, at.isoformat())
        )


def due(returns: Mapping[str, datetime], now: datetime) -> dict[str, datetime]:
    return {key: at for key, at in returns.items() if at <= now}


def notice(titles: Sequence[str], clean: Callable[[str], str]) -> str:
    """Words for a pop-up. It can appear over a shared screen, so the rule for text that leaves the app applies."""
    first = titles[0]
    if clean(first) != first:
        return f"戻る時刻になった作業が{len(titles)}件あります。"
    short = first if len(first) <= 40 else first[:39] + "…"
    return f"「{short}」" + (f"　ほか{len(titles) - 1}件" if len(titles) > 1 else "")


def due_first(tasks: Iterable[Task], waiting: Mapping[str, datetime]) -> list[Task]:
    """Longest overdue on top. Everything else keeps its order."""
    ranked = list(tasks)
    top = sorted((t for t in ranked if t.id in waiting), key=lambda t: waiting[t.id])
    return top + [t for t in ranked if t.id not in waiting]
