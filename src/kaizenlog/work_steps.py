"""Private instructions from the previous document version, selected by the user."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, replace

from .workspace import _COLUMNS, Board, Conflict, Task, _decode


@dataclass(frozen=True, slots=True)
class Step:
    check_id: str
    label: str
    instruction: str
    source_revision: int
    selected: bool = False


def _assignment(db: sqlite3.Connection, task: Task) -> tuple[int, dict[str, int]]:
    """Return this version's attachment revision and the last explicit selection."""
    attach, choice = db.execute(
        """SELECT MAX(CASE WHEN event='attach' THEN revision END),
                  MAX(CASE WHEN event='steps' THEN revision END)
           FROM events WHERE task_id=? AND revision<=?""",
        (task.id, task.revision),
    ).fetchone()
    attach = attach or 1
    if not choice or choice < attach:
        return attach, {}
    links = db.execute(
        "SELECT check_id, source FROM work_step_links WHERE task_id=? AND revision=?",
        (task.id, choice),
    )
    return attach, dict(links)


def _at(db: sqlite3.Connection, task_id: str, revision: int) -> Task:
    row = db.execute(
        f"SELECT {_COLUMNS} FROM events WHERE task_id=? AND revision=?", (task_id, revision)
    ).fetchone()
    if row is None:
        raise Conflict("以前の手順を照合できません。作業履歴を確認してください。")
    return _decode(row)


def _steps(db: sqlite3.Connection, task: Task, changed: bool) -> tuple[Step, ...]:
    attached, selected = _assignment(db, task)
    if changed:
        # While a file is stale only the old plan is viewable. Reuse comes
        # after the new attachment, when every previous verdict has been reset.
        previous, inherited, selected = task, selected, {}
    else:
        if attached == 1:
            return ()
        previous = _at(db, task.id, attached - 1)
        if not previous.target or previous.project != task.project:
            return ()
        _, inherited = _assignment(db, previous)
    eligible = {c.id for c in task.checks if changed or c.state == "pending"}
    result = []
    sources = {previous.revision: previous}
    for check in previous.checks:
        if check.id not in eligible:
            continue
        source, instruction = previous.revision, check.follow_up
        if check.state == "pending" and check.id in inherited:
            source = inherited[check.id]
            if source not in sources:
                sources[source] = _at(db, task.id, source)
            record = sources[source]
            if record.project == task.project and source < previous.revision:
                instruction = next((c.follow_up for c in record.checks if c.id == check.id), "")
        if instruction:
            result.append(Step(check.id, check.label, instruction, source, selected.get(check.id) == source))
    return tuple(result)


def previous_steps(board: Board, task: Task, *, changed: bool = False) -> tuple[Step, ...]:
    if not task.target or not task.checks or task.status == "done":
        return ()
    with board._connection() as db:
        return _steps(db, task, changed)


def use_steps(board: Board, task: Task, ids: Iterable[str]) -> Task:
    """Keep only references to selected instructions. Never copy an observation."""
    chosen = frozenset(ids)
    options = previous_steps(board, task)
    if not options or not chosen <= {s.check_id for s in options}:
        raise ValueError("この版に引き継ぐ手順を確認してください。")
    if chosen == {s.check_id for s in options if s.selected}:
        return board._save(task, task, verify_target=True)
    updated = replace(task, event="steps", updated_at=board.now(), revision=task.revision + 1)

    def link(db: sqlite3.Connection):
        if options != _steps(db, task, False):
            raise Conflict("手順が変更されました。再読み込みして選び直してください。")
        db.execute("""CREATE TABLE IF NOT EXISTS work_step_links (
            task_id TEXT NOT NULL, revision INTEGER NOT NULL, check_id TEXT NOT NULL,
            source INTEGER NOT NULL, PRIMARY KEY(task_id, revision, check_id)
        )""")
        db.executemany(
            "INSERT INTO work_step_links(task_id, revision, check_id, source) VALUES (?,?,?,?)",
            ((task.id, updated.revision, s.check_id, s.source_revision)
             for s in options if s.check_id in chosen),
        )

    return board._save(task, updated, verify_target=True, validate=link)
