"""Deterministic, local-only views of explicit human checks. No provider lookup."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from .privacy import make_redactor
from .workspace import VERDICTS, Board, Check, Conflict, Task

CURRENT = ("current", "none")
EVENTS = {
    "create": "中断を保存",
    "resume": "再開",
    "pause": "再び中断",
    "edit": "内容を編集",
    "attach": "対象を再指定",
    "add": "確認項目を追加",
    "remove": "確認項目を除外",
    "judge": "確認結果を記録",
    "correct": "結果を訂正",
    "reset": "結果を取消",
    "observe": "観測メモを更新",
    "complete": "作業を完了",
    "reopen": "作業に戻す",
}


@dataclass(frozen=True)
class Snapshot:
    day: date
    tasks: tuple[Task, ...]
    files: dict[str, str]

    def state(self, task: Task) -> str:
        return self.files[task.id]

    def checks(self, task: Task) -> tuple[Check, ...]:
        if self.state(task) in CURRENT:
            return task.checks
        return tuple(Check(c.id, c.label) for c in task.checks)

    def today(self, task: Task) -> tuple[Check, ...]:
        return tuple(
            c
            for c in self.checks(task)
            if c.checked_at and datetime.fromisoformat(c.checked_at).date() == self.day
        )

    @property
    def today_counts(self) -> tuple[int, int]:
        items = [c for task in self.tasks for c in self.today(task)]
        return (sum(c.state == "confirmed" for c in items), sum(c.state == "investigate" for c in items))


def snapshot(board: Board, focused: str = "", *, home_tasks: tuple[Task, ...] | None = None) -> Snapshot:
    """Inspect the selected attachment and any version whose outcomes would be reused."""
    day = board.now().date()
    tasks = board.tasks() if home_tasks is None else home_tasks
    selected = next((t for t in tasks if t.id == focused), None)
    states: dict[str, str] = {}
    seen = {}
    for task in tasks:
        if not task.target:
            states[task.id] = "none"
        elif (
            task == selected
            or (home_tasks is None and selected and selected.project and task.project == selected.project)
            or any(c.checked_at.startswith(day.isoformat()) for c in task.checks)
        ):
            key = (task.target, task.stamp)
            if key not in seen:
                seen[key] = board.inspect(task)
            states[task.id] = seen[key]
        else:
            states[task.id] = "uninspected"
    return Snapshot(day, tasks, states)


@dataclass(frozen=True)
class Drafts:
    source: Snapshot
    task_id: str
    daily: str
    request: str
    handoff: str
    history: str


def check_sources(board: Board, drafts: Drafts) -> None:
    if snapshot(board, drafts.task_id) != drafts.source:
        raise Conflict("日付、作業または対象ファイルが変わりました。下書きを開き直してください。")


# Shared text is opt-in per item. Raw evidence, filenames, project/task names and AI claims
# never enter this pipeline. Drop an entire sensitive line instead of leaving a path suffix.
_PRIVATE = re.compile(
    r"[\\/]|@|(?:\d[ -]?){3,}|(?:bearer\s+|password|token|secret|key\s*[=:]|api[_ -]?key|sk-)",
    re.IGNORECASE,
)


def _cleaner(board: Board) -> Callable[[str], str]:
    redact = make_redactor(board.cfg.privacy.redact_patterns, "［非表示］")

    def clean(text: str) -> str:
        if _PRIVATE.search(text):
            return "［非表示］"
        return redact(text) if redact else text

    return clean


def _sentence(text: str) -> str:
    return text if text.endswith(("。", "！", "!", "？", "?", ".")) else text + "。"


def _result(c: Check, clean) -> str:
    if c.share and c.result:
        return clean(c.result)
    return ""


def _daily(view: Snapshot, clean) -> str:
    lines = []
    hidden = {"confirmed": 0, "investigate": 0}
    for task in view.tasks:
        for c in view.today(task):
            text = _result(c, clean)
            if not text:
                hidden[c.state] += 1
            elif c.state == "confirmed":
                lines.append(_sentence(text))
            else:
                lines.append(_sentence(text) + "原因を調査する。")
    if hidden["confirmed"]:
        lines.append(f"確認済み {hidden['confirmed']}件。")
    if hidden["investigate"]:
        lines.append(f"要調査 {hidden['investigate']}件。原因を切り分ける。")
    return "\n".join(lines) or "今日の確認結果はまだありません。"


def _request(view: Snapshot, task: Task, clean) -> str:
    if view.state(task) not in CURRENT:
        return "確認するファイルを指定し直し、最新の状態を確認してから依頼してください。"
    lines = []
    problems = [c for c in task.checks if c.state == "investigate"]
    waiting = sum(c.state == "pending" for c in task.checks)
    confirmed = [c for c in task.checks if c.state == "confirmed"]
    hidden = 0
    need_steps = False
    for c in problems:
        detail = _result(c, clean)
        if detail:
            lines.append(_sentence(detail))
        request = clean(c.request) if c.share and c.request else ""
        if request:
            lines.append(_sentence(request))
        else:
            need_steps = True
            if not detail:
                hidden += 1
    if hidden:
        lines.append(f"要調査の項目が{hidden}件あります。")
    if need_steps:
        lines.append("問題の再現条件と原因を切り分け、再確認の手順を示してください。")
    if waiting:
        lines.append(f"未確認の項目が{waiting}件あります。確認手順を提案してください。")
    if confirmed:
        results = [_sentence(text) for c in confirmed if (text := _result(c, clean))]
        lines.append(f"確認済み {len(confirmed)}件" + ("　" + " ".join(results) if results else ""))
    if not problems and not waiting:
        lines.append("追加で確認すべき点があれば、理由と確認方法を教えてください。")
    return "\n".join(lines)


def _handoff(view: Snapshot, task: Task) -> str:
    if view.state(task) not in CURRENT:
        return "対象の変更・移動を確認し、ファイルを指定し直す。以前の版の判定は使わない。"
    steps = []
    for c in task.checks:
        if c.state == "investigate":
            steps.append(_sentence(c.follow_up or f"「{c.label}」の原因を調べる"))
            if c.observed:
                steps.append("観測メモ　" + c.observed)
    waiting = [c for c in task.checks if c.state == "pending"]
    if task.next_step:
        steps.append(
            ("作業メモ　" if steps or task.checks and not waiting else "") + _sentence(task.next_step)
        )
    for item in waiting:
        steps.append(f"未確認　{item.label}")
        if item.observed:
            steps.append("観測メモ　" + item.observed)
    if not steps:
        steps.append("確認項目はすべて確認済み。" if task.checks else "次の一手を決める。")
    steps.append(f"作業　{task.project + ' ／ ' if task.project else ''}{task.title}")
    if task.target:
        steps.append(f"対象　{Path(task.target).name}")
    if task.progress:
        steps.append(f"進み具合　{task.progress}")
    return "\n".join(steps)


def _history(board: Board, view: Snapshot, task: Task) -> str:
    lines = [f"{task.project or task.title} の進捗", "", "現在の状態"]
    for item in view.tasks:
        if item.id == task.id or (task.project and item.project == task.project):
            status = {"active": "作業中", "paused": "中断", "done": "完了"}[item.status]
            lines.append(f"・{item.title}（{status}）")
            if view.state(item) == "uninspected":
                lines.append("　以前の記録です。対象の現在の版は未照合です。")
            elif view.state(item) not in CURRENT:
                lines.append("　対象を再指定してください。")
            else:
                if item.progress:
                    lines.append("　進み具合　" + item.progress)
                for c in item.checks:
                    lines.append(f"　{VERDICTS[c.state]}　{c.label}" + (f"　{c.result}" if c.result else ""))
    lines.extend(("", "操作履歴（当時の記録、新しい順）"))
    history = board.project_history(task)
    revisions = {(e.id, e.revision): e for e in history}
    for event in history:
        lines.append(f"{event.updated_at:%Y-%m-%d %H:%M}　{event.title}　{EVENTS.get(event.event, '編集')}")
        previous = revisions.get((event.id, event.revision - 1))
        if previous and event.event in ("judge", "correct", "reset", "observe"):
            for c in event.checks:
                if c not in previous.checks:
                    lines.append(f"　{VERDICTS[c.state]}　{c.label}" + (f"　{c.result}" if c.result else ""))
                    if c.observed:
                        lines.append("　観測メモ　" + c.observed)
    return "\n".join(lines)


def make_drafts(board: Board, task: Task) -> Drafts:
    view = snapshot(board, task.id)
    if task not in view.tasks:
        raise Conflict("作業が変更されました。再読み込みしてください。")
    clean = _cleaner(board)
    return Drafts(
        view,
        task.id,
        _daily(view, clean),
        _request(view, task, clean),
        _handoff(view, task),
        _history(board, view, task),
    )
