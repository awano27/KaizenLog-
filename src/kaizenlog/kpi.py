"""北極星KPIの自己計測。決定論・読み取り専用・ネットワーク不使用。

0 と「計測不能」を混同しない。読めない・記録が無い項目は理由付きで計測不能とする。
as_of は基準日（当日扱い）で、窓はその前日までを含む。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

from .coachledger import COACH_LEDGER
from .config import Config
from .decay import DECAY_LEDGER
from .decision import section_asks_user, section_has_user_marks
from .memory import MEMORY_FILE, load_entries
from .note_paths import resolve_daily_note
from .vault import DECISION_MARKER, extract_section, read_text_preserve_newlines

WINDOWS: tuple[int, ...] = (7, 28)
Ledger = Literal["ok", "missing", "unreadable"]


@dataclass(frozen=True)
class DecisionWindow:
    days: int
    presented: int
    filled: int
    unreadable: int


@dataclass(frozen=True)
class ActionLedger:
    state: Ledger
    total: int = 0
    done: int = 0
    unmeasurable: int = 0
    graduated: int = 0
    retired: int = 0
    malformed: int = 0
    done_undated: int = 0
    synced_in_window: dict[int, int] = field(default_factory=dict)


@dataclass(frozen=True)
class FireLedger:
    name: str
    state: Ledger
    fired: bool = False
    last_fired: str | None = None
    malformed: int = 0


@dataclass(frozen=True)
class KpiReport:
    as_of: date
    decision: tuple[DecisionWindow, ...]
    actions: ActionLedger
    decay: FireLedger
    coach: FireLedger


def _is_iso(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return date.fromisoformat(value[:10]).isoformat() == value[:10]
    except ValueError:
        return False


def _window_days(last_day: date, n: int) -> list[date]:
    return [last_day - timedelta(days=k) for k in range(n)]


def measure_decision(cfg: Config, last_day: date, n: int) -> DecisionWindow:
    presented = filled = unreadable = 0
    for day in _window_days(last_day, n):
        resolution = resolve_daily_note(cfg, day)
        if resolution.status in ("conflict", "unsupported"):
            unreadable += 1
            continue
        path = resolution.path
        if path is None or not path.is_file():
            continue
        try:
            content = read_text_preserve_newlines(path)
        except (OSError, ValueError):
            unreadable += 1
            continue
        section = extract_section(content, DECISION_MARKER)
        if section is None or not section_asks_user(section):
            continue
        presented += 1
        if section_has_user_marks(section):
            filled += 1
    return DecisionWindow(days=n, presented=presented, filled=filled, unreadable=unreadable)


def _read_jsonl(path: Path) -> tuple[Ledger, list[dict], int]:
    if not path.is_file():
        return "missing", [], 0
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "unreadable", [], 0
    rows: list[dict] = []
    malformed = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            malformed += 1
            continue
        if isinstance(d, dict):
            rows.append(d)
        else:
            malformed += 1
    return "ok", rows, malformed


def measure_actions(memory_dir: Path, bounds: dict[int, tuple[str, str]]) -> ActionLedger:
    state, rows, malformed = _read_jsonl(Path(memory_dir) / MEMORY_FILE)
    if state != "ok":
        return ActionLedger(state=state)
    malformed += sum(1 for r in rows if "id" not in r)
    live = [e for e in load_entries(memory_dir) if e.status != "superseded"]
    done = [e for e in live if e.status == "done"]
    return ActionLedger(
        state="ok",
        total=len(live),
        done=len(done),
        unmeasurable=sum(1 for e in live if e.status == "unmeasurable"),
        graduated=sum(1 for e in live if e.status == "graduated"),
        retired=sum(1 for e in live if e.status == "retired"),
        malformed=malformed,
        done_undated=sum(1 for e in done if not _is_iso(e.done_date)),
        synced_in_window={
            n: sum(1 for e in done if _is_iso(e.done_date) and start <= e.done_date[:10] <= end)
            for n, (start, end) in bounds.items()
        },
    )


def measure_decay(memory_dir: Path) -> FireLedger:
    state, rows, malformed = _read_jsonl(Path(memory_dir) / DECAY_LEDGER)
    if state != "ok":
        return FireLedger(name="風化", state=state)
    events = [r for r in rows if "ref_id" in r]
    malformed += len(rows) - len(events)
    dates = [str(r["date"]) for r in events if _is_iso(r.get("date"))]
    return FireLedger(
        name="風化",
        state="ok",
        fired=bool(events),
        last_fired=max(dates) if dates else None,
        malformed=malformed,
    )


def measure_coach(memory_dir: Path) -> FireLedger:
    state, rows, malformed = _read_jsonl(Path(memory_dir) / COACH_LEDGER)
    if state != "ok":
        return FireLedger(name="コーチ検証", state=state)
    rows_with_id = [r for r in rows if "id" in r]
    malformed += len(rows) - len(rows_with_id)
    judged = [r for r in rows_with_id if r.get("status") in ("pass", "fail")]
    dates = [str(r["verdict_date"]) for r in judged if _is_iso(r.get("verdict_date"))]
    return FireLedger(
        name="コーチ検証",
        state="ok",
        fired=bool(judged),
        last_fired=max(dates) if dates else None,
        malformed=malformed,
    )


def compute_kpi(cfg: Config, as_of: date) -> KpiReport:
    last_day = as_of - timedelta(days=1)
    decision = tuple(measure_decision(cfg, last_day, n) for n in WINDOWS)
    bounds = {
        n: ((last_day - timedelta(days=n - 1)).isoformat(), last_day.isoformat())
        for n in WINDOWS
    }
    memory_dir = Path(cfg.memory_path)
    return KpiReport(
        as_of=as_of,
        decision=decision,
        actions=measure_actions(memory_dir, bounds),
        decay=measure_decay(memory_dir),
        coach=measure_coach(memory_dir),
    )


def _pct(part: int, whole: int) -> int:
    return round(100 * part / whole)


def _decision_line(w: DecisionWindow) -> str:
    tail = f"（読めなかったノート{w.unreadable}日）" if w.unreadable else ""
    if w.presented == 0:
        return f"- 直近{w.days}日: 計測不能（提示なし）{tail}"
    return f"- 直近{w.days}日: {w.filled}/{w.presented}日（{_pct(w.filled, w.presented)}%）{tail}"


def _action_lines(a: ActionLedger) -> list[str]:
    if a.state == "missing":
        return ["- 台帳なし（suggestions.jsonl が見つかりません）"]
    if a.state == "unreadable":
        return ["- 計測不能（読み取り失敗: suggestions.jsonl）"]
    malformed = [f"- 不正行: {a.malformed}行（読み飛ばし）"] if a.malformed else []
    if a.total == 0:
        reason = "読める提案なし" if a.malformed else "提案なし"
        return [f"- 計測不能（{reason}）", *malformed]
    lines = [
        f"- 累計: {a.done}/{a.total}（done / 総件数。superseded は除外）",
        f"- 終端内訳: unmeasurable {a.unmeasurable}・graduated {a.graduated}・retired {a.retired}",
    ]
    for n in WINDOWS:
        if a.done_undated:
            lines.append(f"- 直近{n}日の窓内遷移は計測不能（遷移日未記録 {a.done_undated}件）")
        else:
            lines.append(f"- 直近{n}日の窓内に同期された完了: {a.synced_in_window[n]}件")
    if a.done_undated or a.done:
        lines.append("  （done_date は台帳に同期された日。チェックした日ではない）")
    return lines + malformed


def _fire_text(f: FireLedger) -> str:
    if f.state == "missing":
        text = "台帳なし"
    elif f.state == "unreadable":
        text = "計測不能（読み取り失敗）"
    elif not f.fired:
        text = "未発火"
    elif f.last_fired:
        text = f"最終発火 {f.last_fired}"
    else:
        text = "計測不能（日付なし）"
    if f.malformed:
        text += f"（不正行{f.malformed}行）"
    return text


def _kpi_body(report: KpiReport) -> list[str]:
    lines = ["KPI-1 朝決算カード記入率"]
    lines.extend(_decision_line(w) for w in report.decision)
    lines.append("KPI-2 アクション消化")
    lines.extend(_action_lines(report.actions))
    lines.append("KPI-3 学習ループ稼働状態")
    lines.append("- 較正: 計測不能（記録なし）")
    lines.append(f"- 風化（decay_ledger）: {_fire_text(report.decay)}")
    lines.append(f"- コーチ検証（coach_ledger）: {_fire_text(report.coach)}")
    return lines


def format_kpi_report(report: KpiReport) -> str:
    head = f"北極星KPI（基準日 {report.as_of.isoformat()}、窓は前日まで）"
    return "\n".join([head, "", *_kpi_body(report)])


def format_kpi_weekly_section(report: KpiReport) -> str:
    last_day = report.as_of - timedelta(days=1)
    head = f"朝決算カードと完了の窓は {last_day.isoformat()} まで。累計と学習ループは実行時点の台帳による。"
    return "\n".join(["## 北極星KPI（自己計測）", "", head, "", *_kpi_body(report)])
