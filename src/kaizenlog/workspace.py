"""Local work records. Each committed revision is also its own history entry."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime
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

    def _save(self, original: Task | None, changed: Task) -> Task:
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
            if changed != original:
                db.execute(
                    f"INSERT INTO events ({_COLUMNS}) VALUES (?,?,?,?,?)",
                    (changed.id, changed.revision, changed.event, changed.updated_at.isoformat(), encoded),
                )
        return changed

    def _change(self, task: Task, event: str, **fields) -> Task:
        updated = replace(task, **fields)
        if updated != task:
            updated = replace(updated, updated_at=self.now(), revision=task.revision + 1, event=event)
        return self._save(task, updated)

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

    def pause(self, task: Task) -> Task:
        if task.status == "done":
            raise ValueError("完了した作業は「作業に戻す」を選んでください。")
        if task.status == "paused":
            return self._save(task, task)
        return self._change(task, "pause", status="paused", paused_at=self.now())

    def resume(self, task: Task) -> Task:
        if task.status == "done":
            raise ValueError("完了した作業は「作業に戻す」を選んでください。")
        return self._change(task, "resume", status="active")

    def complete(self, task: Task) -> Task:
        if any(c.state != "confirmed" for c in task.checks):
            raise ValueError("未確認または要調査の項目が残っています。")
        self._require_target(task)
        return self._change(task, "complete", status="done")

    def reopen(self, task: Task) -> Task:
        if task.status != "done":
            raise ValueError("この作業はまだ完了していません。")
        return self._change(task, "reopen", status="paused", paused_at=self.now())

    def add_check(self, task: Task, label: str) -> Task:
        if task.status == "done":
            raise ValueError("先に作業に戻してください。")
        label = _text(label, 240, required=True)
        if any(c.label == label for c in task.checks):
            raise ValueError("同じ確認項目が既にあります。")
        check = Check(uuid4().hex, label)
        return self._change(task, "add", checks=(*task.checks, check))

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
        check_id: str,
        state: Verdict,
        *,
        observed: str = "",
        result: str = "",
        request: str = "",
        follow_up: str = "",
        share: bool = False,
    ) -> Task:
        """A judgement can only be made here, bound to one item and document version."""
        old = self._item(task, check_id)
        if state == "pending":
            evidence = _text(observed, 1500)
            if evidence:
                self._require_target(task)
            check = Check(old.id, old.label, observed=evidence)
            event = "observe" if old.state == "pending" else "reset"
        else:
            self._require_target(task)
            check = Check(
                old.id,
                old.label,
                state,
                _text(observed, 1500),
                _text(result),
                share,
                _text(request) if state == "investigate" else "",
                _text(follow_up) if state == "investigate" else "",
                self.now().isoformat(),
            )
            if (old.state, old.observed, old.result) == (check.state, check.observed, check.result):
                check = replace(check, checked_at=old.checked_at)
                if check == old:
                    return self._save(task, task)
            event = "judge" if old.state == "pending" else "correct"
        return self._change(task, event, checks=tuple(check if c.id == check_id else c for c in task.checks))

    @staticmethod
    def inspect(task: Task) -> str:
        return work_files.inspect_file(Path(task.target), task.stamp) if task.target else "none"

    def _require_target(self, task: Task) -> None:
        if self.inspect(task) not in ("none", "current"):
            raise Conflict("対象が移動・変更されたか、読み取れません。確認する対象を指定し直してください。")

    def attach(self, task: Task, path: Path) -> Task:
        stamp = work_files.fingerprint(path)
        if (task.target, task.stamp) == (str(path), stamp):
            return self._save(task, task)
        title = path.name if task.target and task.title == Path(task.target).name else task.title
        return self._change(
            task,
            "attach",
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
