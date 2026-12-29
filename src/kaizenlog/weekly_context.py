"""週次事前集約: weekly-kaizen が一次データとして読む決定論 Markdown。"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Sequence

from .aiwork import top_friction_sessions
from .experiments import (
    detect_regressions,
    format_effect_size,
    load_experiments,
    target_met,
)
from .file_lock import locked_read_modify_write
from .memory import load_entries
from .promptledger import format_ledger_line, ledger_status_counts, load_prompt_ledger
from .promptroi import PromptROIRow, format_weekly_roi_section
from .stats import load_stats
from .vault import WEEKLY_CONTEXT_MARKER, atomic_write_text, upsert_section


def _goal_minutes_for_day(stats: dict, category: str | None) -> float | None:
    if not category:
        return None
    by_cat = stats.get("by_category") if isinstance(stats.get("by_category"), dict) else {}
    v = by_cat.get(category)
    if isinstance(v, (int, float)):
        return float(v)
    return None


def monday_of(d: date) -> date:
    """月曜始まりの週の初日。"""
    return d - timedelta(days=d.weekday())


def parse_iso_week(week: str) -> date:
    """YYYY-Www → その週の月曜日。"""
    s = week.strip().upper()
    if "-W" not in s:
        raise ValueError(f"週指定は YYYY-Www 形式です: {week!r}")
    year_s, _, w_s = s.partition("-W")
    year = int(year_s)
    w = int(w_s)
    # ISO 週: その年の第 w 週の月曜
    return date.fromisocalendar(year, w, 1)


def iso_week_label(week_start: date) -> str:
    iso = week_start.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def weekly_review_path(daily_notes_dir: Path, week_start: date) -> Path:
    """Weekly Reviews/YYYY-Www.md"""
    return Path(daily_notes_dir) / "Weekly Reviews" / f"{iso_week_label(week_start)}.md"


def expired_recommendation(hits: int, n: int) -> str:
    """expired 実験の採否推奨ラベル（表示のみ。frontmatter は書かない）。

    自動で status を adopted/rejected に書き換えない理由:
    frontmatter 簡易パーサでの書換はノート破損リスクが高く、
    採否の最終決定は人間に残す。スキルは決定済みの内容だけを反映する。
    """
    if n <= 0:
        return "実測不足"
    if hits * 2 > n:
        return "✅採用推奨"
    return "❌棄却推奨"


def _format_token_count(n: float) -> str:
    """123456 → 123k のような短縮。"""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M".replace(".0M", "M")
    if n >= 1000:
        # 整数寄りは k
        if abs(n - round(n / 1000) * 1000) < 50:
            return f"{int(round(n / 1000))}k"
        return f"{n / 1000:.1f}k"
    return f"{int(n)}"


def format_ai_tokens_week_line(stats_list: list[dict]) -> str:
    """AI トークン週計行。v1（output_tokens 無し）の日は分母除外。全日欠損は -。"""
    totals: list[float] = []
    for s in stats_list:
        ai = s.get("ai") if isinstance(s.get("ai"), dict) else {}
        v = ai.get("output_tokens")
        if isinstance(v, (int, float)):
            totals.append(float(v))
    if not totals:
        return "AIトークン: -"
    week_sum = sum(totals)
    day_avg = week_sum / len(totals)
    return (
        f"AIトークン: 週計 {_format_token_count(week_sum)}"
        f" / 日平均 {_format_token_count(day_avg)}"
        f"（{len(totals)}日分の v2 統計）"
    )


def _experiment_as_of(exp, as_of: date):
    """週次表示用に、基準日より後の実測を除いた実験コピーを返す。"""
    return replace(
        exp,
        measurements={d: v for d, v in exp.measurements.items() if d <= as_of},
    )


def render_weekly_context(
    stats_dir: Path,
    memory_dir: Path,
    experiments_dir: Path,
    week_start: date,
    *,
    roi_rows: Sequence[PromptROIRow] | None = None,
    kpi_sec: str | None = None,
) -> str:
    """対象週（月曜始まり7日）の集約 Markdown。LLM 不使用。

    roi_rows: CLI 側で計算した ROI（レンダラはセッションを暗黙走査しない）。
    """
    days = [week_start + timedelta(days=i) for i in range(7)]
    week_label = iso_week_label(week_start)
    lines: list[str] = [
        f"# 週次コンテキスト {week_label}",
        f"対象: {days[0].isoformat()} 〜 {days[-1].isoformat()}（月曜始まり）",
        "",
        "## 日別カテゴリと合計",
        "",
    ]

    week_cat: dict[str, float] = {}
    ai_rows: list[str] = []
    week_stats: list[dict] = []
    for d in days:
        loaded = load_stats(stats_dir, 1, d)
        if not loaded:
            lines.append(f"- {d.isoformat()}: 記録なし")
            continue
        s = loaded[0]
        week_stats.append(s)
        by_cat = s.get("by_category") if isinstance(s.get("by_category"), dict) else {}
        total = s.get("total_minutes", 0)
        cat_bits = ", ".join(
            f"{k} {float(v):.0f}分"
            for k, v in sorted(by_cat.items(), key=lambda x: -float(x[1]))[:5]
        ) or "（カテゴリなし）"
        lines.append(f"- {d.isoformat()}: 合計 {float(total):.0f}分 / {cat_bits}")
        for k, v in by_cat.items():
            week_cat[k] = week_cat.get(k, 0.0) + float(v)
        ai = s.get("ai") if isinstance(s.get("ai"), dict) else {}
        cost = ai.get("est_cost_usd")
        cost_s = f"${float(cost):.2f}" if isinstance(cost, (int, float)) else "-"
        sources = ai.get("sources") if isinstance(ai.get("sources"), dict) else {}
        src_s = ", ".join(f"{n}:{b.get('sessions', 0)}" for n, b in sources.items()) or "-"
        ai_rows.append(
            f"| {d.isoformat()} | {ai.get('sessions', 0)} | {ai.get('fragmented', 0)} | "
            f"{ai.get('tool_errors') if ai.get('tool_errors') is not None else '-'} | {ai.get('interruptions') if ai.get('interruptions') is not None else '-'} | "
            f"{ai.get('retry_chains', 0)} | {cost_s} | {src_s} |"
        )

    lines.append("")
    lines.append("### 週合計（カテゴリ）")
    if week_cat:
        for k, v in sorted(week_cat.items(), key=lambda x: -x[1]):
            lines.append(f"- {k}: {v:.0f}分")
    else:
        lines.append("- （データなし）")

    lines.extend(
        [
            "",
            "## AIテレメトリ週次推移",
            "",
            "| 日 | セッション | 細切れ | エラー | 中断 | リトライ | 推定コスト | ソース |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
        ]
    )
    if ai_rows:
        lines.extend(ai_rows)
    else:
        lines.append("| （記録なし） |  |  |  |  |  |  |  |")
    lines.append("")
    lines.append(f"- {format_ai_tokens_week_line(week_stats)}")

    # 摩擦ワースト: 日次は決定論シグナルのみ。質の LLM 判定は週次スキルへ
    # （ai_work_deep_review の観点でマーカー外に書く）
    digests: list[dict] = []
    for s in week_stats:
        ai = s.get("ai") if isinstance(s.get("ai"), dict) else {}
        raw = ai.get("session_digests")
        if isinstance(raw, list):
            for d in raw:
                if isinstance(d, dict):
                    digests.append(d)
    worst = top_friction_sessions(digests, limit=3)
    lines.extend(
        [
            "",
            "## ⚠ 摩擦ワーストセッション",
            "",
            "スコア = ツールエラー + 中断×5 + リトライ関与×5。"
            "観測された摩擦のみ。入力/出力の品質は直接証拠がないため Unknown。",
            "",
        ]
    )
    if not worst:
        lines.append("- （摩擦セッションなし、または session_digests 未保存）")
    else:
        for i, d in enumerate(worst, 1):
            day = d.get("day") or "?"
            proj = d.get("project") or "?"
            title = (d.get("title") or "（内容なし）").strip() or "（内容なし）"
            # 一行化
            title = " ".join(str(title).split())
            err = int(d.get("tool_errors") or 0)
            inter = int(d.get("interruptions") or 0)
            retry = int(d.get("retry_touch") or 0)
            score = err + inter * 5 + retry * 5
            ended = " / 末尾エラー" if d.get("ended_in_error") else ""
            tests = " / テスト実行あり" if d.get("tests_run") else ""
            edits = int(d.get("edits") or 0)
            metrics_text = (f'エラー{err}・中断{inter}・変更{edits}{tests}{ended}'
                            if d.get('tool_metrics_measurable', True)
                            else 'ツールエラー・中断・変更は未計測')
            lines.append(
                f"{i}. {day} 「{proj}」 score={score} "
                f"（{metrics_text}）: {title}"
            )
    lines.append("")

    # アクション実績（superseded / 終端 status は現役分母から除外）
    from .memory import (
        TERMINAL_STATUSES,
        _is_iso_date,
        causal_mismatch_metrics,
        compute_action_stats,
        load_entries,
    )

    entries = [entry for entry in load_entries(memory_dir) if _is_iso_date(entry.date)]
    week_start_s = days[0].isoformat()
    week_end_s = days[-1].isoformat()
    week_entries = [
        e
        for e in entries
        if e.status != "superseded"
        and e.status not in TERMINAL_STATUSES
        and week_start_s <= e.date <= week_end_s
    ]
    closed_n = sum(
        1
        for e in entries
        if e.status in TERMINAL_STATUSES
        and week_start_s <= e.date <= week_end_s
    )
    proposed = len(week_entries)
    done = sum(1 for e in week_entries if e.status == "done")
    judged = sum(
        1
        for e in week_entries
        if e.verdict in ("pass", "fail") and e.verdict_stage == "confirmed"
    )
    passed = sum(
        1
        for e in week_entries
        if e.verdict == "pass" and e.verdict_stage == "confirmed"
    )
    open_list = [e for e in week_entries if e.status == "proposed"]
    done_rate = f"{round(100 * done / proposed)}%" if proposed else "-"
    pass_rate = f"{round(100 * passed / judged)}%" if judged else "-"
    closed_part = f" / 終了: {closed_n}件" if closed_n else ""
    lines.extend(
        [
            "",
            "## アクション実績（対象週の提案 / 現在の状態）",
            "",
            "- status・判定は現在の台帳値。週末時点の状態復元はしていない。",
            f"- 週の提案: {proposed}件 / 消化: {done}件（{done_rate}） / "
            f"判定: {judged}件 / PASS: {passed}件（{pass_rate}）{closed_part}",
            "",
            "### 未完了",
        ]
    )
    if open_list:
        for e in sorted(open_list, key=lambda x: x.id):
            lines.append(f"- {e.id}: {e.action[:80]}")
    else:
        lines.append("- （なし）")

    # §E: チェックなし達成 = 行動と指標の因果が弱いシグナル
    week_end = days[-1]
    stats_win = compute_action_stats(entries, week_end)
    causal = causal_mismatch_metrics(entries)
    undone = int(getattr(stats_win, "undone_passed", 0) or 0)
    lines.extend(["", "### チェックなし達成（因果の弱い指標）", ""])
    if undone or causal:
        lines.append(
            f"- 直近窓でチェックなし達成: {undone}件"
            "（行動していないのに指標が目標到達 = 提案の失敗シグナル）"
        )
        if causal:
            lines.append(
                "- 新規提案を抑制する指標（現在の全台帳・対象週外を含む）: "
                + ", ".join(sorted(causal)[:12])
            )
        lines.append(
            "- 同じ指標への新規アクションは避け、行動が測れる別指標へ切り替える。"
        )
    else:
        lines.append("- （該当なし）")

    # 実験（採否は表示のみ。frontmatter status は書き換えない — 人間が最終決定）
    experiments = [
        _experiment_as_of(exp, week_end)
        for exp in load_experiments(experiments_dir)
        # start が欠落した旧記録は時点を確認できないため残す。未来日が明示された
        # 実験だけを対象週へ混入させない。
        if exp.start is None or exp.start <= week_end
    ]
    lines.extend(
        [
            "",
            "## 実験サマリー（週末までの計測 / 現在のstatus）",
            "",
            "- 実測値は週末までの累積。status は現在のfrontmatter値であり、週末時点の状態復元ではない。",
        ]
    )
    running = [e for e in experiments if e.status == "running"]
    expired = [e for e in experiments if e.status == "expired"]
    adopted = [e for e in experiments if e.status == "adopted"]
    for exp in running:
        es = format_effect_size(exp)
        es_part = f" / {es}" if es else ""
        if exp.measurements:
            last_d = max(exp.measurements)
            lines.append(
                f"- running 「{exp.title}」: 直近 {last_d} = {exp.measurements[last_d]:g}"
                f"{es_part}"
            )
        else:
            lines.append(f"- running 「{exp.title}」: 実測なし{es_part}")
    for exp in expired:
        es = format_effect_size(exp)
        es_part = f" / {es}" if es else ""
        if not exp.measurements:
            rec = expired_recommendation(0, 0)
            lines.append(
                f"- expired 「{exp.title}」: 実測なし（達成率 -）{es_part} → {rec}"
            )
            continue
        hits = sum(
            1
            for v in exp.measurements.values()
            if target_met(v, exp.target_op, exp.target_value)
        )
        n = len(exp.measurements)
        rec = expired_recommendation(hits, n)
        lines.append(
            f"- expired 「{exp.title}」: 達成率 {hits}/{n}"
            f"（{round(100 * hits / n)}%）{es_part} → {rec}"
        )
    regs = detect_regressions(adopted, window=7, as_of=days[-1])
    if regs:
        for exp in regs:
            lines.append(f"- ⚠ 退行: adopted 「{exp.title}」")
    elif adopted:
        lines.append(f"- adopted: {len(adopted)}件（直近7日の退行なし）")

    lines.append(
        "- 注意: PC前景のみ計測。カテゴリ時間の減少はデバイス移行（風船効果）の可能性あり。"
    )
    lines.append(
        "- 採否推奨は表示のみ（frontmatter の status は自動変更しない）。"
    )

    # プロンプト資産台帳: new のみ列挙 + スキル化/却下サマリ
    ledger = load_prompt_ledger(memory_dir)
    counts = ledger_status_counts(ledger)
    new_ents = [e for e in ledger if e.status == "new"]
    lines.extend(["", "## プロンプト資産（現在の台帳状態）", ""])
    lines.append("- status・件数は現在の台帳値。週末時点の状態復元はしていない。")
    if new_ents:
        for e in sorted(new_ents, key=lambda x: (-x.count_total, x.id)):
            lines.append(f"- {format_ledger_line(e)}")
    else:
        lines.append("- （new なし）")
    lines.append(
        f"（スキル化済み {counts['skilled']}件 / 却下 {counts['dismissed']}件）"
    )

    # プロンプト資産ROI（上位3 + skilled削減。データ無し/未注入なら省略）
    if roi_rows:
        roi_sec = format_weekly_roi_section(list(roi_rows), top_n=3)
        if roi_sec:
            lines.extend(["", roi_sec, ""])

    # 今週最大のループ: stats ai.loop_tax.max_episode から選ぶ（概算しない）
    candidates: list[tuple[str, dict]] = []
    has_new_format = False
    for s in week_stats:
        ai = s.get("ai") if isinstance(s.get("ai"), dict) else {}
        lt = ai.get("loop_tax")
        if not isinstance(lt, dict):
            continue
        has_new_format = True
        me = lt.get("max_episode")
        if isinstance(me, dict) and me.get("length"):
            candidates.append((str(s.get("day") or "?"), me))
    if has_new_format and candidates:
        def _rank(item: tuple[str, dict]):
            me = item[1]
            length = int(me.get("length") or 0)
            wt = me.get("wasted_tokens")
            wt_k = int(wt) if isinstance(wt, (int, float)) else -1
            return (length, wt_k)

        day_s, me = max(candidates, key=_rank)
        length = int(me.get("length") or 0)
        wt = me.get("wasted_tokens")
        tok_s = "不明" if wt is None else str(int(wt))
        err_s = "あり" if me.get("has_tool_error") else "なし"
        excerpt = (me.get("excerpt") or "").strip()
        lines.extend(
            [
                "",
                "## 今週最大のループ",
                "",
                f"- 日付: {day_s} / 往復数: {length}"
                f" / 浪費tokens: {tok_s} / tool_error: {err_s}",
            ]
        )
        if excerpt:
            lines.append(f"- 抜粋: {excerpt}")
    # 新形式が無い、または全日 episode 0 → 小節省略

    # 風化した改善（直近7日）
    try:
        from .decay import format_decay_weekly_section, load_decay_events

        decay_ev = load_decay_events(
            memory_dir, window_days=7, as_of=days[-1]
        )
        decay_sec = format_decay_weekly_section(decay_ev)
        if decay_sec:
            lines.extend(["", decay_sec, ""])
    except OSError:
        pass

    # コーチ勝率
    try:
        from .coachledger import format_coach_weekly_section, load_coach_ledger

        coach_sec = format_coach_weekly_section(load_coach_ledger(memory_dir))
        if coach_sec:
            lines.extend(
                [
                    "",
                    coach_sec,
                    "- 注: 勝敗・監視中は現在の台帳状態。週末時点の状態復元はしていない。",
                    "",
                ]
            )
    except OSError:
        pass

    # 北極星KPI（CLI が計算して渡す。読み取りのみ）
    if kpi_sec:
        lines.extend(["", kpi_sec, ""])

    # 申し送りROI（台帳空なら省略）
    try:
        from .handoff import collect_handoff_lessons
        from .handoffledger import (
            build_roi_rows,
            format_weekly_handoff_roi_section,
            load_handoff_ledger,
        )

        h_ledger = load_handoff_ledger(memory_dir)
        if h_ledger:
            # weekly はセッション走査しない（家賃は不明になり得る。fail-closed）
            as_of_w = days[-1]
            lessons = collect_handoff_lessons(
                stats_dir=stats_dir,
                memory_dir=memory_dir,
                as_of=as_of_w,
            )
            # 台帳上の target を1つ使って rows を組む（抑制候補・promoted 件数用）
            t0 = h_ledger[0].target or "."
            rows = build_roi_rows(
                target=t0,
                lessons=lessons,
                ledger=h_ledger,
                sessions=[],
                prompts=[],
                memory_dir=memory_dir,
                stats_dir=stats_dir,
                as_of=as_of_w,
            )
            h_sec = format_weekly_handoff_roi_section(rows, h_ledger)
            if h_sec:
                lines.extend(
                    [
                        "",
                        h_sec,
                        "- 注: status・ROIは現在の台帳状態。週末時点の状態復元はしていない。",
                        "",
                    ]
                )
    except OSError:
        pass

    # 目標トレース（自己申告達成度は転記可。AI による達成/未達の断定はしない）
    lines.extend(["", "## 目標", ""])
    goal_days = 0
    goal_rows: list[str] = []
    achieved_vals: list[int] = []
    for s in week_stats:
        gt = s.get("goal_text")
        if not (isinstance(gt, str) and gt.strip()):
            continue
        goal_days += 1
        d = s.get("day") or "?"
        gc = s.get("goal_category")
        mins = _goal_minutes_for_day(s, gc if isinstance(gc, str) else None)
        raw_ach = s.get("goal_achieved")
        ach_label = "—"
        if isinstance(raw_ach, (int, float)):
            n = max(0, min(100, int(raw_ach)))
            ach_label = f"{n}%（自己申告）"
            achieved_vals.append(n)
        mid = ""
        if isinstance(gc, str) and gc.strip() and mins is not None:
            mid = f" @{gc.strip()}（実測 {mins:.1f}分）"
        elif isinstance(gc, str) and gc.strip():
            mid = f" @{gc.strip()}"
        goal_rows.append(f"- {d}: {gt.strip()}{mid} ｜ 達成度: {ach_label}")
    if goal_days == 0:
        lines.append("- 目標記入なし")
    else:
        lines.append(f"- 目標設定日数: 7日中{goal_days}日")
        if achieved_vals:
            avg = sum(achieved_vals) / len(achieved_vals)
            lines.append(
                f"- 申告あり日の平均達成度: {avg:.0f}%（{len(achieved_vals)}日）"
            )
        else:
            lines.append("- 申告あり日の平均達成度: —（未申告）")
        lines.extend(goal_rows)
    lines.append("")
    return "\n".join(lines)


def _default_weekly_frontmatter(week_start: date) -> str:
    label = iso_week_label(week_start)
    return (
        "---\n"
        f'title: "{label} Weekly Review"\n'
        f"date: {week_start.isoformat()}\n"
        "tags: [type/weekly-review]\n"
        "---\n"
    )


def write_weekly_context(
    daily_notes_dir: Path,
    body_md: str,
    week_start: date,
) -> Path:
    """Weekly Reviews ノートの weekly-context マーカー区間へ upsert（マーカー外は不変）。"""
    path = weekly_review_path(daily_notes_dir, week_start)
    path.parent.mkdir(parents=True, exist_ok=True)
    with locked_read_modify_write(path):
        if path.is_file():
            from .vault import read_text_preserve_newlines
            content = read_text_preserve_newlines(path)
        else:
            content = _default_weekly_frontmatter(week_start) + "\n"
        updated = upsert_section(content, WEEKLY_CONTEXT_MARKER, body_md, position="top")
        atomic_write_text(path, updated)
    return path
