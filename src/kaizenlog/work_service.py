"""Explicit local work saves. Human JSON is authoritative, Markdown is recoverable."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from uuid import uuid4

from .config import Config
from .human_input import HumanOperation, apply_human_operation, load_human_day, project_human_day
from .journal_service import execute_report_no_llm, preview_report_no_llm
from .work_history import WorkItem, load_work_history, work_items


@dataclass(frozen=True, slots=True)
class WorkResult:
    status: str
    reason: str
    report: str = ""


def finish_operation(day: date, project: str, outcome: str, next_action: str) -> HumanOperation:
    return HumanOperation(
        f"work-{uuid4().hex}", day, "work_entry",
        {"project": project.strip(), "outcome": outcome.strip(), "next_action": next_action.strip()},
        None, None,
    )


def resume_operation(day: date, item: WorkItem) -> HumanOperation:
    return HumanOperation(
        f"resume-{uuid4().hex}", day, "work_resume",
        {"project": item.project, "source_day": item.day.isoformat(), "source_id": item.operation_id},
        None, None,
    )


def save_work(cfg: Config, op: HumanOperation, *, expected_revision: int) -> WorkResult:
    """Persist the pair together, then project only the confirmed day's managed sections."""
    day = op.target_day
    if op.kind not in {"work_entry", "work_resume", "personal_rule"}:
        return WorkResult("invalid", "この操作は作業記録ではありません。")
    human = load_human_day(cfg, day)
    if human.status == "invalid" or human.revision != expected_revision:
        return WorkResult("conflict", human.reason or "本人入力が変更されました。対象日を再表示してください。")
    if op.kind == "personal_rule":
        if any(rule.payload == op.payload for rule in load_work_history(cfg, day, current=human).rules):
            return WorkResult("idempotent", "同じルールはすでに保存済みです。")
    elif op.kind == "work_resume":
        pending = load_work_history(cfg, day, current=human).pending()
        if not any(item.day.isoformat() == op.payload.get("source_day")
                   and item.operation_id == op.payload.get("source_id") and item.project == op.payload.get("project")
                   for item in pending):
            return WorkResult("stale", "再開候補が変更されています。対象日を再表示してください。")
    else:
        previous = next((item for item in work_items(human) if item.project == op.payload.get("project")), None)
        if previous:
            # A repeated click should retry incomplete projections without duplicating the entry.
            original = next(r.operation for r in human.history if r.operation.operation_id == previous.operation_id)
            if original.kind == op.kind and original.payload == op.payload:
                op = original
    saved = apply_human_operation(cfg, day, op, expected_revision=expected_revision)
    if saved.status not in {"saved", "idempotent"} or saved.revision is None:
        return WorkResult(saved.status, saved.reason or "本人入力を保存できませんでした。")
    projection = project_human_day(cfg, day, expected_revision=saved.revision, create_note=True)
    if projection.status not in {"applied", "already_applied"}:
        return WorkResult("partial_failure", "本人入力のみ保存済み。日誌を確認してください。"
                          + (projection.reason or projection.status))
    if op.kind == "personal_rule":
        return WorkResult("saved", "自分のルールを保存しました。外部ツールの設定は変更していません。")
    if op.kind == "work_resume":
        return WorkResult("saved", "再開を記録しました。完了状態は変更していません。")
    try:
        preview = preview_report_no_llm(cfg, day)
        if preview.status == "ready" and dict(preview.snapshot.human_days)[day.isoformat()].revision == saved.revision:
            report = execute_report_no_llm(cfg, preview)
            if report.status == "generated":
                return WorkResult("saved", "日誌と日報を保存しました。", preview.snapshot.rendered_markdown)
            reason = report.error or report.status
        else:
            reason = preview.reason or "本人入力が更新されました。"
    except (OSError, ValueError, RuntimeError) as exc:
        reason = str(exc)
    return WorkResult("partial_failure", f"日誌は保存済み。日報を再生成してください。{reason}")
