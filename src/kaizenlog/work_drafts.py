"""Deterministic, local-only views of explicit human checks. No provider lookup."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from . import work_files
from .privacy import make_redactor
from .work_report import NOTHING, Key, WorkLine, compose, work_lines
from .work_steps import Step, previous_steps
from .workspace import VERDICTS, Board, Check, Conflict, Task

CURRENT = ("current", "none")
EVENTS = {
    "create": "中断を保存",
    "resume": "再開",
    "pause": "再び中断",
    "edit": "内容を編集",
    "attach": "対象を再指定",
    "steps": "前の版から使う手順を選択",
    "add": "確認項目を追加",
    "remove": "確認項目を除外",
    "judge": "確認結果を記録",
    "correct": "結果を訂正",
    "recheck": "本人が再確認",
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
    versions: dict[str, str]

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

    def matches_filter(self, task: Task, kind: str) -> bool:
        if kind == "file":
            return self.state(task) in ("changed", "missing", "unavailable")
        return task.status != "done" and self.state(task) in CURRENT and any(
            c.state == kind for c in task.checks
        )

    def remaining(self) -> tuple[int, int, int, int]:
        """Count unresolved checks across all pages, separate from today's outcomes."""
        pending = issues = earlier = files = 0
        for task in self.tasks:
            if self.matches_filter(task, "file"):
                files += 1
            elif task.status != "done" and self.state(task) in CURRENT:
                for check in task.checks:
                    if check.state == "pending":
                        pending += 1
                    elif check.state == "investigate":
                        issues += 1
                        earlier += datetime.fromisoformat(check.checked_at).date() < self.day
        return pending, issues, earlier, files


def snapshot(board: Board, focused: str = "", *, home_tasks: tuple[Task, ...] | None = None) -> Snapshot:
    """Home filters cover every page. Drafts verify every result they use."""
    day = board.now().date()
    tasks = board.tasks() if home_tasks is None else home_tasks
    selected = next((t for t in tasks if t.id == focused), None)
    states: dict[str, str] = {}
    versions: dict[str, str] = {}
    seen = {}
    for task in tasks:
        if not task.target:
            states[task.id] = "none"
        elif (
            home_tasks is not None
            or task == selected
            or (selected and selected.project and task.project == selected.project)
            or any(c.checked_at.startswith(day.isoformat()) for c in task.checks)
        ):
            key = (task.target, task.stamp)
            if key not in seen:
                seen[key] = work_files.inspect_version(Path(task.target), task.stamp)
            states[task.id], versions[task.id] = seen[key]
        else:
            states[task.id] = "uninspected"
    return Snapshot(day, tasks, states, versions)


@dataclass(frozen=True)
class Drafts:
    source: Snapshot
    task_id: str
    daily: str
    request: str
    handoff: str
    history: str
    previous_days: dict[date, str]
    checks: dict[date, str]
    work: dict[date, tuple[WorkLine, ...]]

    def report(self, day: date, keys: Iterable[Key]) -> str:
        return compose(self.work.get(day, ()), keys, self.checks.get(day, ""))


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


def masking_reason(text: str) -> str:
    """Name the reason for an already masked line without echoing the value."""
    match = _PRIVATE.search(text)
    if not match:
        return "設定した非表示条件"
    first = match[0][0]
    if first.isdigit():
        return "3桁以上の数字"
    if first in "\\/":
        return "パスの区切り記号"
    if first == "@":
        return "メールアドレスの記号"
    return "認証情報に似た表記"


def _sentence(text: str) -> str:
    return text if text.endswith(("。", "！", "!", "？", "?", ".")) else text + "。"


def shared_lines(
    state: str, result: str, request: str, share: bool, clean: Callable[[str], str]
) -> tuple[str, str]:
    """The editor and both drafts use exactly the same approved sentences.

    Raw observations, titles and private next steps are deliberately not inputs.
    An empty string means that only the aggregate count should be used.
    """
    if not share or state not in ("confirmed", "investigate"):
        return "", ""
    report = _sentence(clean(result.strip())) if result.strip() else ""
    if report and state == "investigate":
        report = "要調査　" + report
    ask = _sentence(clean(request.strip())) if state == "investigate" and request.strip() else ""
    return report, "\n".join(s for s in (report, ask) if s)


def _daily_lines(checks: Iterable[Check], clean: Callable[[str], str]) -> str:
    lines = []
    hidden = {"confirmed": 0, "investigate": 0}
    for c in checks:
        if c.state == "pending":
            continue
        text, _ = shared_lines(c.state, c.result, c.request, c.share, clean)
        if text:
            lines.append(text)
        else:
            hidden[c.state] += 1
    if hidden["confirmed"]:
        lines.append(f"確認済み {hidden['confirmed']}件。")
    if hidden["investigate"]:
        lines.append(f"要調査 {hidden['investigate']}件。")
    return "\n".join(lines)


def _request(view: Snapshot, task: Task, clean) -> str:
    if view.state(task) not in CURRENT:
        return "確認するファイルを指定し直し、最新の状態を確認してから依頼してください。"
    lines = []
    problems = [c for c in task.checks if c.state == "investigate"]
    waiting = sum(c.state == "pending" for c in task.checks)
    confirmed = [c for c in task.checks if c.state == "confirmed"]
    hidden = 0
    for c in problems:
        _, request = shared_lines(c.state, c.result, c.request, c.share, clean)
        if request:
            lines.append(request)
        else:
            hidden += 1
    if hidden:
        lines.append(f"要調査の項目が{hidden}件あります。")
    if waiting:
        lines.append(f"未確認の項目が{waiting}件あります。")
    if confirmed:
        lines.append(f"確認済み {len(confirmed)}件。")
        for c in confirmed:
            _, text = shared_lines(c.state, c.result, c.request, c.share, clean)
            if text:
                lines.append(text)
    return "\n".join(lines) or NOTHING


def _handoff(view: Snapshot, task: Task, plans: tuple[Step, ...]) -> str:
    if view.state(task) not in CURRENT:
        lines = ["対象の変更・移動を確認し、ファイルを指定し直す。以前の版の判定は使わない。"]
        if plans:
            lines.append("前の版で予定していた手順（自分用・参考）")
            lines.extend(f"・{plan.label}　{plan.instruction}" for plan in plans)
        return "\n".join(lines)
    steps = []
    for c in task.checks:
        if c.state == "investigate":
            steps.append(_sentence(c.follow_up) if c.follow_up else f"要調査　{c.label}")
            if c.observed:
                steps.append("観測メモ　" + c.observed)
    waiting = [c for c in task.checks if c.state == "pending"]
    if task.next_step:
        steps.append(
            ("作業メモ　" if steps or task.checks and not waiting else "") + _sentence(task.next_step)
        )
    chosen = {plan.check_id: plan.instruction for plan in plans if plan.selected}
    for item in waiting:
        steps.append(f"未確認　{item.label}")
        if item.id in chosen:
            steps.append("手順　" + chosen[item.id])
        if item.observed:
            steps.append("観測メモ　" + item.observed)
    if not steps:
        steps.append("確認項目はすべて確認済み。" if task.checks else f"次に確認すること　{task.title}")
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
        if previous and event.event in ("judge", "correct", "recheck", "reset", "observe"):
            for c in event.checks:
                if c not in previous.checks:
                    lines.append(f"　{VERDICTS[c.state]}　{c.label}" + (f"　{c.result}" if c.result else ""))
                    if c.observed:
                        lines.append("　観測メモ　" + c.observed)
                    if c.checked_at:
                        lines.append(f"　確認日時　{datetime.fromisoformat(c.checked_at):%Y-%m-%d %H:%M}")
                    if c.follow_up:
                        lines.append("　次の自分へ　" + c.follow_up)
    return "\n".join(lines)


def make_drafts(board: Board, task: Task) -> Drafts:
    view = snapshot(board, task.id)
    if task not in view.tasks:
        raise Conflict("作業が変更されました。再読み込みしてください。")
    clean = _cleaner(board)
    checks = {day: _daily_lines(items, clean) for day, items in board.past_checks(view.day).items()}
    checks[view.day] = _daily_lines((c for item in view.tasks for c in view.today(item)), clean)
    work = work_lines(board, view.tasks, clean)
    reports = {
        day: compose(work.get(day, ()), (s.key for s in work.get(day, ()) if s.chosen), checks.get(day, ""))
        for day in checks.keys() | work.keys()
    }
    return Drafts(
        view,
        task.id,
        reports.pop(view.day),
        _request(view, task, clean),
        _handoff(view, task, previous_steps(board, task, changed=view.state(task) not in CURRENT)),
        _history(board, view, task),
        reports,
        checks,
        work,
    )
