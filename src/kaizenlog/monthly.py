"""月次実績レポート。本人の進捗、PC計測、工数配分を独立して扱う。"""

from __future__ import annotations

import json
import math
from calendar import monthrange
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from .config import Config
    from .human_input import HumanDay

from .effort import BUCKET_PRIVATE
from .file_lock import locked_read_modify_write
from .memory import MemoryEntry
from .report import _fmt_minutes
from .vault import MONTHLY_MARKER, atomic_write_text, upsert_section


@dataclass
class MonthlyReport:
    year: int
    month: int
    work_days: int = 0
    total_minutes: float = 0.0
    project_minutes: dict[str, float] = field(default_factory=dict)
    project_days: dict[str, set[str]] = field(default_factory=dict)
    commits: dict[str, dict[str, int]] = field(default_factory=dict)
    proposed: int = 0
    done: int = 0
    pass_n: int = 0
    fail_n: int = 0
    undone_pass: int = 0
    days_without_effort: int = 0
    days_scanned: int = 0
    pc_days: int = 0
    pc_minutes: float = 0.0
    pc_only_days: int = 0
    pc_only_minutes: float = 0.0


def _month_days(year: int, month: int) -> list[date]:
    last = monthrange(year, month)[1]
    return [date(year, month, d) for d in range(1, last + 1)]


def _valid_minutes(value: object) -> bool:
    return (
        isinstance(value, (float, int)) and not isinstance(value, bool)
        and 0 <= value < math.inf
    )


def load_month_stats(stats_dir: Path, year: int, month: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for d in _month_days(year, month):
        p = Path(stats_dir) / f"{d.isoformat()}.json"
        if not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("day", d.isoformat()) == d.isoformat():
            out.append(data)
    return out


def aggregate_monthly(
    stats_list: Sequence[Mapping[str, Any]],
    entries: Sequence[MemoryEntry],
    *,
    year: int,
    month: int,
) -> MonthlyReport:
    rep = MonthlyReport(year=year, month=month)
    for st in stats_list:
        rep.days_scanned += 1
        day_s = str(st.get("day") or "")
        # PC時間には私的利用も含み得る。工数や稼働日数には決して足さない。
        pc = st.get("total_minutes")
        observed = _valid_minutes(pc)
        if observed:
            rep.pc_days += 1
            rep.pc_minutes += pc
        effort = st.get("effort")
        mins_map = effort.get("minutes") if isinstance(effort, Mapping) else None
        if (not isinstance(mins_map, Mapping) or not mins_map
                or not all(_valid_minutes(value) for value in mins_map.values())):
            rep.days_without_effort += 1
            if observed:
                rep.pc_only_days += 1
                rep.pc_only_minutes += pc
            continue
        day_total = effort.get("total_minutes")
        if not _valid_minutes(day_total) or day_total == 0:
            day_total = sum(mins_map.values())
        # 業務分のみを稼働日にカウント（私的のみの日は稼働日にしない）
        work_day = False
        for name, raw in mins_map.items():
            m = float(raw or 0)
            if m <= 0:
                continue
            rep.project_minutes[str(name)] = rep.project_minutes.get(str(name), 0.0) + m
            if str(name) != BUCKET_PRIVATE:
                work_day = True
            if day_s:
                rep.project_days.setdefault(str(name), set()).add(day_s)
        if work_day:
            rep.work_days += 1
            rep.total_minutes += day_total - float(mins_map.get(BUCKET_PRIVATE) or 0)

        # outcome_git
        og = st.get("outcome_git")
        if isinstance(og, list):
            for item in og:
                if not isinstance(item, Mapping):
                    continue
                label = str(item.get("repo_label") or "repo")
                bucket = rep.commits.setdefault(
                    label, {"commits": 0, "insertions": 0, "deletions": 0}
                )
                bucket["commits"] += int(item.get("commits") or 0)
                bucket["insertions"] += int(item.get("insertions") or 0)
                bucket["deletions"] += int(item.get("deletions") or 0)

    # 台帳: 当月提案
    prefix = f"{year:04d}-{month:02d}-"
    month_entries = [e for e in entries if (e.date or "").startswith(prefix)]
    # status は後勝ち load 済み想定
    by_id: dict[str, MemoryEntry] = {}
    for e in month_entries:
        by_id[e.id] = e
    for e in by_id.values():
        rep.proposed += 1
        if e.status == "done":
            rep.done += 1
        if e.verdict == "pass" and e.verdict_stage == "confirmed":
            rep.pass_n += 1
            if e.status != "done":
                rep.undone_pass += 1
        elif e.verdict == "fail" and e.verdict_stage == "confirmed":
            rep.fail_n += 1

    # 提案数・指標達成は当月提案日のエントリのみ（by_id 後勝ち）。
    return rep


def preview_monthly(cfg: Config, year: int, month: int) -> str:
    """Build the same read-only report for Home and CLI."""
    from .delight_views import load_monthly_human_overlays
    from .memory import load_entries

    stats = load_month_stats(cfg.stats_path, year, month)
    report = aggregate_monthly(stats, load_entries(cfg.memory_path), year=year, month=month)
    return render_monthly_markdown(
        report,
        human_overlays=load_monthly_human_overlays(cfg, year, month),
        source_stats_by_day={row["day"]: row for row in stats if isinstance(row.get("day"), str)},
    )


def _append_progress(
    lines: list[str],
    rep: MonthlyReport,
    humans: Mapping[str, HumanDay],
    sources: Mapping[str, Mapping[str, object]],
) -> None:
    if not humans:
        return
    from .human_input import _escape_projection_text, human_overlay_lines
    from .work_history import work_items

    projects: dict[str, list[str]] = {}
    corrections: list[str] = []
    for day_key, human in sorted(humans.items()):
        if human.day.isoformat() != day_key or (human.day.year, human.day.month) != (rep.year, rep.month):
            continue
        for item in work_items(human):
            rows = projects.setdefault(item.project, [])
            rows.append(f"- {day_key}")
            if item.outcome:
                rows.append(f"  - 成果　{_escape_projection_text(item.outcome)}")
            if item.next_action:
                source = f"（{item.source_id}）" if item.source_id else ""
                rows.append(f"  - 次の一手{source}　{_escape_projection_text(item.next_action)}")
        extra = human_overlay_lines(human, source_stats=sources.get(day_key), include_work=False)
        if extra:
            corrections.extend([f"#### {day_key}", *extra, ""])
    if projects:
        lines.extend(["### 案件別の進捗（本人入力）", ""])
        for project, rows in projects.items():
            lines.extend([f"#### {_escape_projection_text(project) or '案件未指定'}", "", *rows, ""])
    if corrections:
        lines.extend(["### 本人入力・手動訂正（測定値とは別）", "", *corrections])


def render_monthly_markdown(
    rep: MonthlyReport,
    *,
    human_overlays: Mapping[str, HumanDay] | None = None,
    source_stats_by_day: Mapping[str, Mapping[str, object]] | None = None,
) -> str:
    label = f"{rep.year:04d}-{rep.month:02d}"
    lines = [f"## 📅 {label} の実績", ""]
    _append_progress(lines, rep, human_overlays or {}, source_stats_by_day or {})
    lines.extend(["### PC計測と工数", ""])
    if rep.pc_days:
        lines.append(
            f"PCアクティブ時間 {_fmt_minutes(rep.pc_minutes)}"
            f"（{rep.pc_days}日分の計測、私的利用を含む場合があります）"
        )
        if rep.pc_only_days:
            lines.append(
                f"- うち未配分 {_fmt_minutes(rep.pc_only_minutes)}"
                f"（工数記録のない{rep.pc_only_days}日分）"
            )
    else:
        lines.append("PCアクティブ時間は未計測です。")
    if rep.days_without_effort:
        lines.append(f"※ {rep.days_without_effort}日分は工数記録がないため、工数の集計から除外しています。")
    lines.append("")
    if rep.work_days <= 0:
        lines.extend(["工数記録のある稼働日がありません。案件別工数は未確定です。", ""])
    else:
        _append_allocations(lines, rep)

    if rep.proposed or rep.work_days:
        lines.extend(["### 改善アクション", ""])
        lines.append(
            f"- 提案 {rep.proposed}件 / チェック完了 {rep.done}件 / "
            f"指標達成 {rep.pass_n}件（うちチェックなし {rep.undone_pass}件）"
        )
        if rep.fail_n:
            lines.append(f"- 指標未達 {rep.fail_n}件")
        lines.append("")
    return "\n".join(lines)


def _append_allocations(lines: list[str], rep: MonthlyReport) -> None:
    avg = rep.total_minutes / rep.work_days
    lines.append(
        f"稼働 {rep.work_days}日 / 合計 {_fmt_minutes(rep.total_minutes)} / "
        f"1日平均 {_fmt_minutes(avg)}（工数記録のある日のみ）"
    )
    lines.append("")
    lines.append("### プロジェクト別")
    lines.append("")
    lines.append("| つけ先 | 時間 | 割合 | 稼働日数 |")
    lines.append("| --- | ---: | ---: | ---: |")
    total = rep.total_minutes or 1.0
    # 私的を最後
    items = sorted(
        ((k, v) for k, v in rep.project_minutes.items() if k != BUCKET_PRIVATE and v > 0),
        key=lambda x: (-x[1], x[0]),
    )
    priv = rep.project_minutes.get(BUCKET_PRIVATE, 0.0)
    for name, mins in items:
        pct = mins / total * 100
        days_n = len(rep.project_days.get(name, set()))
        lines.append(
            f"| {name} | {_fmt_minutes(mins)} | {pct:.0f}% | {days_n}日 |"
        )
    if priv > 0:
        days_n = len(rep.project_days.get(BUCKET_PRIVATE, set()))
        lines.append(
            f"| {BUCKET_PRIVATE} | {_fmt_minutes(priv)} | — | {days_n}日 |"
        )
    lines.append("")

    if rep.commits:
        lines.append("### 成果")
        lines.append("")
        for label_r, c in sorted(rep.commits.items(), key=lambda x: (-x[1]["commits"], x[0])):
            if c["commits"] <= 0:
                continue
            lines.append(
                f"- {label_r}: コミット {c['commits']}件"
                f"（+{c['insertions']}/-{c['deletions']}）"
            )
        lines.append("")


def write_monthly(
    vault_monthly_dir: Path,
    year: int,
    month: int,
    body: str,
) -> Path:
    """monthly_dir/YYYY-MM.md の MONTHLY_MARKER 区間を更新。"""
    vault_monthly_dir = Path(vault_monthly_dir)
    vault_monthly_dir.mkdir(parents=True, exist_ok=True)
    path = vault_monthly_dir / f"{year:04d}-{month:02d}.md"
    with locked_read_modify_write(path):
        if path.is_file():
            from .vault import read_text_preserve_newlines
            content = read_text_preserve_newlines(path)
        else:
            content = f"# {year:04d}-{month:02d}\n\n"
        atomic_write_text(
            path, upsert_section(content, MONTHLY_MARKER, body, position="bottom")
        )
    return path
