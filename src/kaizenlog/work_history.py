"""Project history derived from local, cancellable daily human inputs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .config import Config
from .human_input import HumanDay, HumanOperation, load_human_day
from .memory import load_entries


@dataclass(frozen=True, slots=True)
class WorkItem:
    day: date
    project: str
    outcome: str
    next_action: str
    operation_id: str
    source_id: str | None = None


def work_items(human: HumanDay) -> tuple[WorkItem, ...]:
    """Latest active pair per project, ordered by last edit. Legacy fields share the unnamed project."""
    if human.status != "loaded":
        return ()
    by_project: dict[str, WorkItem] = {}
    for record in human.history:
        op = record.operation
        if not record.active or op.kind not in {"work_entry", "outcome", "next_action"}:
            continue
        data = op.payload
        project = str(data.get("project", ""))
        previous = by_project.pop(project, None)
        if op.kind == "work_entry":
            item = WorkItem(human.day, project, str(data["outcome"]), str(data["next_action"]), op.operation_id)
        elif op.kind == "outcome":
            item = WorkItem(human.day, project, str(data["text"]), previous.next_action if previous else "",
                            op.operation_id, previous.source_id if previous else None)
        else:
            item = WorkItem(human.day, project, previous.outcome if previous else "", str(data["text"]),
                            op.operation_id, str(data["source_id"]) if data.get("source_id") else None)
        by_project[project] = item
    return tuple(by_project.values())


@dataclass(frozen=True, slots=True)
class WorkHistory:
    as_of: date
    items: tuple[WorkItem, ...] = ()  # newest first
    resumes: tuple[HumanOperation, ...] = ()
    warnings: tuple[str, ...] = ()
    rules: tuple[HumanOperation, ...] = ()
    unavailable_actions: frozenset[str] = frozenset()

    def render_rules(self) -> str:
        return "\n".join(f"・{op.payload['text']}（{op.target_day}）" for op in self.rules)

    def pending(self) -> tuple[WorkItem, ...]:
        """A newer entry, including an empty next step, supersedes an older plan."""
        seen = set()
        resumed = {(op.payload["source_day"], op.payload["source_id"]) for op in self.resumes}
        pending = []
        for item in self.items:
            if item.project in seen:
                continue
            seen.add(item.project)
            if (item.day < self.as_of and item.next_action and item.source_id not in self.unavailable_actions
                    and (item.day.isoformat(), item.operation_id) not in resumed):
                pending.append(item)
        return tuple(pending)

    def render(self, project: str | None = None) -> str:
        rows: list[tuple[date, str]] = []
        for item in self.items:
            if project is not None and project != item.project:
                continue
            lines = [f"{item.day}　{item.project or '案件未指定'}"]
            if item.outcome:
                lines.append(f"  成果　{item.outcome}")
            if item.next_action:
                lines.append(f"  次回　{item.next_action}")
            rows.append((item.day, "\n".join(lines)))
        for op in self.resumes:
            data = op.payload
            if project is None or project == data["project"]:
                rows.append((op.target_day, f"{op.target_day}　{data['project'] or '案件未指定'}"
                                            f"\n  再開　{data['source_day']} の続き（完了とは別に記録）"))
        rows.sort(key=lambda row: row[0], reverse=True)
        return "\n\n".join([*self.warnings, *(text for _, text in rows)]) or "まだ作業記録がありません。"


def load_work_history(cfg: Config, day: date, *, current: HumanDay | None = None) -> WorkHistory:
    """Read dated entries only, without creating locks, indexing titles, or guessing business days."""
    vault = Path(cfg.vault_dir).expanduser()
    directory = vault / ".kaizenlog" / "human"
    dates = {day}
    try:
        directory.resolve().relative_to(vault.resolve())
        if directory.is_dir():
            for path in directory.glob("????-??-??.json"):
                try:
                    candidate = date.fromisoformat(path.stem)
                except ValueError:
                    continue
                if candidate <= day and path.stem == candidate.isoformat():
                    dates.add(candidate)
    except (OSError, ValueError, RuntimeError):
        return WorkHistory(day, warnings=("案件履歴の保存先を確認できません。",))
    items = []
    resumes = []
    rules = []
    warnings = []
    for candidate in sorted(dates, reverse=True):
        human = current if current and candidate == current.day else load_human_day(cfg, candidate)
        if human.status == "invalid":
            warnings.append(f"{candidate} の本人入力は読めません。履歴に抜けがあります。")
            continue
        items.extend(reversed(work_items(human)))
        resumes.extend(r.operation for r in human.history if r.active and r.operation.kind == "work_resume")
        rules.extend(r.operation for r in reversed(human.history) if r.active and r.operation.kind == "personal_rule")
    # Keep the historical plan visible even after the associated action closes.
    linked = {item.source_id for item in items if item.source_id}
    if linked:
        linked.difference_update(entry.id for entry in load_entries(cfg.memory_path)
                                 if entry.status == "proposed" and entry.date <= day.isoformat())
    return WorkHistory(day, tuple(items), tuple(resumes), tuple(warnings), tuple(rules), frozenset(linked))
