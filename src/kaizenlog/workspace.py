"""Local work records. Each committed revision is also its own history entry."""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from . import work_files
from .config import Config, default_config_path, write_config_file


class Conflict(ValueError):
    """The user must see newer data before editing again."""


Verdict = Literal["pending", "confirmed", "investigate"]
VERDICTS = {"pending": "未確認", "confirmed": "確認済み", "investigate": "要調査"}


def setup_local(vault: Path, config_path: Path | None = None) -> Path:
    """Create a local-only configuration after the user accepts the displayed paths."""
    path = config_path or default_config_path()
    work_files.validate_storage(vault, directory=True)
    work_files.validate_storage(path)
    if path.exists() or path.is_symlink():
        raise Conflict("設定が既にあります。上書きせず、アプリを開き直してください。")
    vault.mkdir(parents=True, exist_ok=True)
    write_config_file(path, vault.resolve(), "none", "", expected_bytes=None)
    return path


@dataclass(frozen=True, slots=True)
class Check:
    id: str
    label: str
    state: Verdict = "pending"
    observed: str = ""
    result: str = ""
    share: bool = False
    request: str = ""
    follow_up: str = ""
    checked_at: str = ""

    def __post_init__(self) -> None:
        if (
            not self.label
            or self.state not in VERDICTS
            or type(self.share) is not bool
            or not all(
                isinstance(value, str)
                for value in (
                    self.id,
                    self.label,
                    self.observed,
                    self.result,
                    self.request,
                    self.follow_up,
                    self.checked_at,
                )
            )
        ):
            raise ValueError("確認項目の形式が不正です。")
        if self.state == "pending":
            if any((self.checked_at, self.result, self.share, self.request, self.follow_up)):
                raise ValueError("未確認の項目に古い結果を残すことはできません。")
        elif datetime.fromisoformat(self.checked_at).tzinfo is None:
            raise ValueError("確認日時を読み取れません。")


@dataclass(frozen=True, slots=True)
class Task:
    id: str
    revision: int
    event: str
    updated_at: datetime
    paused_at: datetime
    title: str
    status: Literal["paused", "active", "done"] = "paused"
    project: str = ""
    progress: str = ""
    next_step: str = ""
    ai_report: str = ""
    target: str = ""
    stamp: str = ""
    checks: tuple[Check, ...] = ()


def _text(value: str, limit: int = 500, *, required: bool = False) -> str:
    value = value.strip()
    if required and not value:
        raise ValueError("作業名か確認する内容を入力してください。")
    if any(ord(c) < 32 for c in value) or len(value) > limit:
        raise ValueError(f"改行や制御文字を除き、{limit}文字以内で入力してください。")
    return value


def check_key(label: str) -> str:
    """Treat half/full-width and trailing punctuation variants as one suggestion."""
    return " ".join(unicodedata.normalize("NFKC", label).split()).rstrip("?.。").casefold()


def _decode(row: tuple) -> Task:
    try:
        task_id, revision, event, at, payload = row
        data = json.loads(payload)
        data["paused_at"] = datetime.fromisoformat(data["paused_at"])
        data["checks"] = tuple(Check(**item) for item in data["checks"])
        task = Task(task_id, revision, event, datetime.fromisoformat(at), **data)
        if (
            task.status not in ("paused", "active", "done")
            or task.updated_at.tzinfo is None
            or task.paused_at.tzinfo is None
            or not task.title
            or not all(
                isinstance(value, str)
                for value in (
                    task.title,
                    task.project,
                    task.progress,
                    task.next_step,
                    task.ai_report,
                    task.target,
                    task.stamp,
                    *(c.label for c in task.checks),
                )
            )
            or bool(task.target) != bool(task.stamp)
            or len({c.id for c in task.checks}) != len(task.checks)
        ):
            raise ValueError
        return task
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        raise ValueError("作業記録の形式を読み取れません。元の記録を保護するため更新を止めました。") from exc


_COLUMNS = "task_id, revision, event, at, payload"
_FORMAT = 1
WriteCheck = Callable[[sqlite3.Connection], None]


class Board:
    """One append per operation, serialized across windows by SQLite.

    The primary key for a change is (task id, revision). A reader sees only
    committed records, and a killed writer leaves a recoverable rollback journal.
    No store is created for an empty home screen.
    """

    def __init__(self, cfg: Config, now: Callable[[], datetime] | None = None):
        self.cfg = cfg
        self.now = now or (lambda: datetime.now(ZoneInfo(cfg.timezone)))
        self.path = Path(cfg.vault_dir).expanduser().absolute() / ".kaizenlog" / "work.sqlite3"

    def _check_path(self) -> None:
        work_files.validate_storage(self.path)
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = self.path.with_name(self.path.name + suffix)
            work_files.validate_storage(sidecar)

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        self._check_path()
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        uri = self.path.as_uri() + ("?mode=rwc" if write else "?mode=rw")
        with closing(sqlite3.connect(uri, uri=True, timeout=2, isolation_level=None)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            if write:
                # Deleted text must not stay readable in free pages of the file.
                db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            with db:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if write and not version and not db.execute("SELECT 1 FROM sqlite_master").fetchone():
                    db.execute("""CREATE TABLE events (
                        seq INTEGER PRIMARY KEY, task_id TEXT NOT NULL, revision INTEGER NOT NULL,
                        event TEXT NOT NULL, at TEXT NOT NULL, payload TEXT NOT NULL,
                        UNIQUE(task_id, revision)
                    )""")
                    db.execute(f"PRAGMA user_version={_FORMAT}")
                elif version != _FORMAT:
                    raise ValueError(
                        "この作業記録の形式には対応していません。元のファイルを保存してください。"
                    )
                yield db

    @contextmanager
    def export_lock(self):
        """Exclude other task writers between the last source check and a note write."""
        self._check_path()
        if not self.path.is_file():
            raise Conflict("作業記録が見つかりません。保存先を確認してください。")
        with self._connection(write=True):
            yield

    def tasks(self) -> tuple[Task, ...]:
        self._check_path()
        # SQLite can leave an empty file if the process died creating its first table.
        if not self.path.exists() or self.path.stat().st_size == 0:
            return ()
        with self._connection() as db:
            return self._current_rows(db)

    @staticmethod
    def _current_rows(db: sqlite3.Connection) -> tuple[Task, ...]:
        rows = db.execute(f"""SELECT {_COLUMNS} FROM events
            WHERE seq IN (SELECT MAX(seq) FROM events GROUP BY task_id)
            ORDER BY seq DESC""")
        return tuple(map(_decode, rows))

    def history(self, task_id: str) -> tuple[Task, ...]:
        with self._connection() as db:
            rows = db.execute(f"SELECT {_COLUMNS} FROM events WHERE task_id=? ORDER BY seq DESC", (task_id,))
            return tuple(map(_decode, rows))

    def past_checks(self, before: date) -> dict[date, tuple[Check, ...]]:
        """Rebuild an explicitly requested past report from immutable revisions.

        A correction replaces the original verdict. Rechecks on another day
        start a separate entry, and a cancellation undoes the current verdict.
        A new attachment leaves the old day's history on its old version.
        """
        days: dict[date, dict[tuple[str, str], Check]] = {}
        active: dict[str, dict[str, date]] = {}
        with self._connection() as db:
            rows = db.execute(
                f"""SELECT {_COLUMNS} FROM events
                    WHERE event IN ('judge','correct','recheck','reset','remove','attach')
                    ORDER BY seq"""
            )
            for task in map(_decode, rows):
                old = active.get(task.id, {})
                current = {}
                for check in task.checks:
                    if not check.checked_at:
                        continue
                    day = datetime.fromisoformat(check.checked_at).date()
                    current[check.id] = day
                    if day < before:
                        days.setdefault(day, {})[task.id, check.id] = check
                for key, day in old.items():
                    if day >= before:
                        continue
                    # Only an explicit recheck establishes a second day. RC3
                    # sometimes moved checked_at on a correction, including
                    # when the user revoked permission to share the old text.
                    if (
                        (task.event in ("reset", "remove") and key not in current)
                        or (task.event == "correct" and current.get(key) != day)
                        or (task.event == "attach" and task.updated_at.date() == day)
                    ):
                        days[day].pop((task.id, key), None)
                active[task.id] = current
        return {day: tuple(items.values()) for day, items in days.items()}

    def project_history(self, task: Task) -> tuple[Task, ...]:
        """Include only jobs still assigned to this project. Unnamed jobs stand alone."""
        if not task.project:
            return self.history(task.id)
        with self._connection() as db:
            rows = db.execute(
                f"""SELECT {_COLUMNS} FROM events WHERE task_id IN (
                SELECT task_id FROM events WHERE seq IN (SELECT MAX(seq) FROM events GROUP BY task_id)
                AND json_extract(payload, '$.project')=?
                ) AND json_extract(payload, '$.project')=? ORDER BY seq DESC""",
                (task.project, task.project),
            )
            return tuple(map(_decode, rows))

    @staticmethod
    def _latest(db: sqlite3.Connection, task_id: str) -> Task | None:
        row = db.execute(
            f"SELECT {_COLUMNS} FROM events WHERE task_id=? ORDER BY revision DESC LIMIT 1", (task_id,)
        ).fetchone()
        return _decode(row) if row else None

    @staticmethod
    def _assert_current(actual: Task | None, expected: Task | None) -> None:
        if actual != expected:
            raise Conflict("ほかの画面で作業が更新されました。「再読み込み」で最新の内容を確認してください。")

    def _save(
        self, original: Task | None, changed: Task, *,
        verify_target: bool = False, validate: WriteCheck | None = None,
    ) -> Task:
        data = asdict(changed)
        for key in ("id", "revision", "event", "updated_at"):
            del data[key]
        data["paused_at"] = changed.paused_at.isoformat()
        encoded = json.dumps(data, ensure_ascii=False)
        with self._connection(write=True) as db:
            # Don't keep accepting invisible new entries if a corrupt row blocks the list.
            latest = next((t for t in self._current_rows(db) if t.id == changed.id), None)
            # Retrying the same creation after losing the reply must not create two tasks.
            if (
                original is None
                and latest
                and latest.revision == 1
                and replace(changed, updated_at=latest.updated_at, paused_at=latest.paused_at) == latest
            ):
                return latest
            self._assert_current(latest, original)
            if validate:
                validate(db)
            # A writer may have waited for the lock while the document changed.
            # Compare the exact approved version after checking the current revision.
            if verify_target:
                self._require_target(changed)
            if changed != original:
                db.execute(
                    f"INSERT INTO events ({_COLUMNS}) VALUES (?,?,?,?,?)",
                    (changed.id, changed.revision, changed.event, changed.updated_at.isoformat(), encoded),
                )
        return changed

    def _change(self, task: Task, event: str, *, verify_target: bool = False, **fields) -> Task:
        updated = replace(task, **fields)
        if updated != task:
            updated = replace(updated, updated_at=self.now(), revision=task.revision + 1, event=event)
        return self._save(task, updated, verify_target=verify_target)

    def create(
        self,
        title: str = "",
        *,
        path: Path | None = None,
        project: str = "",
        progress: str = "",
        next_step: str = "",
        ai_report: str = "",
        task_id: str = "",
    ) -> Task:
        stamp = work_files.fingerprint(path) if path else ""
        name = _text(title, 260) or (path.name or str(path) if path else "")
        if not name:
            raise ValueError("一行メモを入力するか、ファイルを選んでください。")
        if task_id and not re.fullmatch("[a-f0-9]{32}", task_id):
            raise ValueError("作業IDが不正です。")
        now = self.now()
        return self._save(
            None,
            Task(
                task_id or uuid4().hex,
                1,
                "create",
                now,
                now,
                name,
                project=_text(project, 100),
                progress=_text(progress),
                next_step=_text(next_step),
                ai_report=_text(ai_report, 2000),
                target=str(path) if path else "",
                stamp=stamp,
            ),
        )

    def edit(self, task: Task, **fields: str) -> Task:
        limits = {"title": 260, "project": 100, "progress": 500, "next_step": 500, "ai_report": 2000}
        if not fields.keys() <= limits.keys():
            raise ValueError("編集できない項目があります。")
        return self._change(
            task, "edit", **{k: _text(v, limits[k], required=k == "title") for k, v in fields.items()}
        )

    def pause(self, task: Task, *, next_step: str = "") -> Task:
        if task.status == "done":
            raise ValueError("完了した作業は「作業に戻す」を選んでください。")
        step = _text(next_step) or task.next_step
        if task.status == "paused" and step == task.next_step:
            return self._save(task, task)
        return self._change(task, "pause", status="paused", paused_at=self.now(), next_step=step)

    def resume(self, task: Task) -> Task:
        if task.status == "done":
            raise ValueError("完了した作業は「作業に戻す」を選んでください。")
        return self._change(task, "resume", status="active")

    def complete(self, task: Task) -> Task:
        if any(c.state != "confirmed" for c in task.checks):
            raise ValueError("未確認または要調査の項目が残っています。")
        return self._change(task, "complete", status="done", verify_target=True)

    def reopen(self, task: Task) -> Task:
        if task.status != "done":
            raise ValueError("この作業はまだ完了していません。")
        return self._change(task, "reopen", status="paused", paused_at=self.now())

    def delete(self, task: Task) -> None:
        """Erase one job and its history. Every other change only adds a revision."""
        with self._connection(write=True) as db:
            self._assert_current(self._latest(db, task.id), task)
            db.execute("DELETE FROM events WHERE task_id=?", (task.id,))
            linked = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            for table in ("work_step_links", "work_suggestion_skips", "work_report_choices", "work_returns"):
                if (table,) in linked:
                    db.execute(f"DELETE FROM {table} WHERE task_id=?", (task.id,))

    def add_check(self, task: Task, label: str) -> Task:
        if task.status == "done":
            raise ValueError("先に作業に戻してください。")
        label = _text(label, 240, required=True)
        key = check_key(label)
        if any(check_key(c.label) == key for c in task.checks):
            raise ValueError("同じ確認項目が既にあります。")
        check = Check(uuid4().hex, label)
        return self._change(task, "add", checks=(*task.checks, check))

    def add_checks(
        self, task: Task, labels: Iterable[str], *, validate: WriteCheck | None = None
    ) -> Task:
        """Commit an explicit selection as one operation, preserving existing verdicts."""
        if task.status == "done":
            raise ValueError("先に作業に戻してください。")

        seen = {check_key(c.label) for c in task.checks}
        checks = list(task.checks)
        for text in labels:
            label = _text(text, 240, required=True)
            if check_key(label) not in seen:
                checks.append(Check(uuid4().hex, label))
                seen.add(check_key(label))
        if len(checks) == len(task.checks):
            raise ValueError("確認する項目を選んでください。既にある項目は追加しません。")
        updated = replace(
            task, checks=tuple(checks), revision=task.revision + 1, updated_at=self.now(), event="add",
        )
        return self._save(task, updated, validate=validate)

    @staticmethod
    def _item(task: Task, check_id: str) -> Check:
        if task.status == "done":
            raise ValueError("先に作業に戻してください。")
        check = next((c for c in task.checks if c.id == check_id), None)
        if check is None:
            raise ValueError("この作業に該当する確認項目がありません。")
        return check

    def remove_check(self, task: Task, check_id: str) -> Task:
        self._item(task, check_id)
        return self._change(task, "remove", checks=tuple(c for c in task.checks if c.id != check_id))

    def review(
        self,
        task: Task,
        check_id: str | None,
        state: Verdict,
        *,
        observed: str = "",
        result: str = "",
        request: str = "",
        follow_up: str = "",
        share: bool = False,
        recheck: bool = False,
    ) -> Task:
        """A judgement can only be made here, bound to one item and document version."""
        if check_id is None:
            if task.checks or task.status == "done":
                raise ValueError("未完了で確認項目がない作業を選んでください。")
            if state == "pending" and not observed.strip():
                raise ValueError("観測を入力するか、判定を選んでください。")
            old = Check(uuid4().hex, task.title)
        else:
            old = self._item(task, check_id)
        if recheck and (not old.checked_at or state == "pending"):
            raise ValueError("再確認では確認済みか要調査を選んでください。")
        if state == "pending":
            evidence = _text(observed, 1500)
            check = Check(old.id, old.label, observed=evidence)
            event = "observe" if old.state == "pending" else "reset"
        else:
            check = Check(
                old.id,
                old.label,
                state,
                _text(observed, 1500),
                _text(result),
                share,
                _text(request) if state == "investigate" else "",
                _text(follow_up) if state == "investigate" else "",
                self.now().isoformat() if recheck or not old.checked_at else old.checked_at,
            )
            event = "recheck" if recheck else "judge" if old.state == "pending" else "correct"
        checks = (check,) if check_id is None else tuple(check if c.id == check_id else c for c in task.checks)
        return self._change(
            task, event, verify_target=True,
            checks=checks,
        )

    @staticmethod
    def inspect(task: Task) -> str:
        return work_files.inspect_file(Path(task.target), task.stamp) if task.target else "none"

    def _require_target(self, task: Task) -> None:
        state = self.inspect(task)
        if state == "changed":
            raise Conflict("対象が変更されました。再読み込みして、確認する版を選び直してください。")
        if state == "missing":
            raise Conflict("対象が見つかりません。移動先を指定し直してください。")
        if state != "none" and state != "current":
            raise Conflict("対象を読み取れません。権限と使用状況を確認し、再読み込みしてください。")

    def attach(self, task: Task, path: Path, *, expected_stamp: str | None = None) -> Task:
        stamp = work_files.fingerprint(path) if expected_stamp is None else expected_stamp
        if not stamp:
            raise Conflict("版を照合できません。再読み込みして対象を指定し直してください。")
        if (task.target, task.stamp) == (str(path), stamp):
            return self._save(task, task, verify_target=True)
        title = path.name if task.target and task.title == Path(task.target).name else task.title
        return self._change(
            task,
            "attach",
            verify_target=True,
            target=str(path),
            stamp=stamp,
            title=title,
            status="paused",
            paused_at=self.now(),
            checks=tuple(Check(c.id, c.label) for c in task.checks),
        )

    def open(self, task: Task) -> None:
        if not task.target:
            raise ValueError("対象ファイルを指定してください。")
        with self._connection() as db:
            self._assert_current(self._latest(db, task.id), task)
        work_files.open_local(Path(task.target), task.stamp)
