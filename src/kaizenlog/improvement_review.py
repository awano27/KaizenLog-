"""Read-only seven-day review for the local Home and CLI views."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import date

from .config import Config
from .experiments import Experiment, load_experiments, metric_display_label, target_met
from .memory import MemoryEntry, humanize_action_body, load_entries, split_action_candidates
from .verdict import parse_pass_condition


def _date(value: object) -> date | None:
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    return None


def _observation(entry: MemoryEntry, done: date, day: date) -> str:
    measured = _date(entry.verdict_date)
    value = entry.verdict_value
    if (
        measured is None or not done <= measured <= day
        or entry.verdict_stage != "confirmed" or entry.verdict not in ("pass", "fail")
        or value is None or not math.isfinite(value)
    ):
        return "未判定"
    condition = parse_pass_condition(entry.action)
    label = "観測値"
    if condition:
        metric, op, threshold = condition
        label = f"{metric_display_label(metric) or metric}（目標 {op} {threshold:g}）"
    result = "目標達成" if entry.verdict == "pass" else "目標未達"
    return f"{measured:%m/%d} {label} {value:g}・{result}"


def _experiment_line(exp: Experiment, start: date, day: date) -> str | None:
    if (exp.start and exp.start > day) or not math.isfinite(exp.target_value):
        return None
    values = [
        value for measured, value in exp.measurements.items()
        if start <= measured <= day and (not exp.start or measured >= exp.start)
        and math.isfinite(value)
    ]
    if not values:
        # Do not infer historical activity from today's mutable experiment status.
        if not exp.start or exp.start < start:
            return None
        return f"・{exp.title}　未判定（観測なし）"
    met = sum(target_met(value, exp.target_op, exp.target_value) for value in values)
    label = metric_display_label(exp.metric) or exp.metric
    return (
        f"・{exp.title}　{label} {exp.target_op} {exp.target_value:g}"
        f"　観測{len(values)}日中{met}日で目標達成"
    )


def render_improvement_review(cfg: Config, day: date) -> str:
    """Summarize dated evidence without syncing checkboxes or judging new outcomes."""
    start = date.fromordinal(max(1, day.toordinal() - 6))
    lines = [f"改善の振り返り（{start}〜{day}）"]
    completed: list[tuple[date, MemoryEntry]] = []
    candidates: list[MemoryEntry] = []
    for entry in load_entries(cfg.memory_path):
        proposed = _date(entry.date)
        if not proposed or proposed > day or not isinstance(entry.action, str):
            continue
        if entry.status == "done":
            done = _date(entry.done_date)
            if done and max(proposed, start) <= done <= day:
                completed.append((done, entry))
        elif entry.status == "proposed" and proposed >= start:
            decision = entry.decision or {}
            decided = _date(decision.get("date"))
            if decided and decided <= day and decision.get("choice") in ("skip", "alternative"):
                continue
            # A future verdict must not influence today's recommendation.
            measured = _date(entry.verdict_date)
            if not measured or measured > day:
                entry = replace(entry, verdict=None, verdict_stage="confirmed")
            if humanize_action_body(entry.action):
                candidates.append(entry)

    if completed:
        completed.sort(key=lambda pair: pair[0], reverse=True)
        lines.append(f"実施 {len(completed)}件" + ("（直近3件を表示）" if len(completed) > 3 else ""))
        for done, entry in completed[:3]:
            lines.append(f"・{done:%m/%d} {humanize_action_body(entry.action)}")
            lines.append(f"　{_observation(entry, done, day)}")
    else:
        lines.append("期間中の実施記録はありません。")

    experiments = [
        line for exp in load_experiments(cfg.experiments_path)
        if (line := _experiment_line(exp, start, day))
    ]
    if experiments:
        lines.append("実験の記録")
        lines.extend(experiments[:3])
        if len(experiments) > 3:
            lines.append(f"ほか{len(experiments) - 3}件")
    if completed or experiments:
        lines.append("指標の達成だけで改善との因果関係は判断できません。")
    else:
        lines.append("指標は未判定です。試した改善は完了を記録してください。")

    candidates.sort(key=lambda e: (e.date, e.id), reverse=True)
    actionable, _ = split_action_candidates(candidates, set())
    if actionable:
        candidate = actionable[0]
        lines.append(f"次に試すなら　{humanize_action_body(candidate.action)}（{candidate.id}）")
    return "\n".join(lines)
