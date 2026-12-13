from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from kaizenlog.config import Config
from kaizenlog.improvement_review import render_improvement_review
from kaizenlog.memory import MemoryEntry, append_entries


DAY = date(2026, 12, 13)
DONE = MemoryEntry(
    "KZN-20261206-001", "2026-12-06", "確認方法を添える｜PASS: ai_avg_turns <= 4",
    status="done", done_date="2026-12-07", verdict="pass",
    verdict_date="2026-12-08", verdict_value=3.5,
)


def _files(root: Path):
    return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}


def test_empty_review_creates_nothing(tmp_path):
    cfg = Config(vault_dir=tmp_path)
    text = render_improvement_review(cfg, DAY)
    assert "2026-12-07〜2026-12-13" in text
    assert "実施記録はありません" in text and "未判定" in text
    assert list(tmp_path.iterdir()) == []


def test_done_and_confirmed_outcomes_are_distinct_and_read_only(tmp_path):
    cfg = Config(vault_dir=tmp_path)
    failed = replace(DONE, id="KZN-20261206-002", verdict="fail", verdict_value=6)
    append_entries(cfg.memory_path, [DONE, failed])
    before = _files(tmp_path)
    text = render_improvement_review(cfg, DAY)
    assert "実施 2件" in text
    assert "確認方法を添える" in text and "PASS:" not in text
    assert "平均往復数" in text and "3.5" in text
    assert "目標達成" in text and "目標未達" in text
    assert "因果" in text
    assert _files(tmp_path) == before


@pytest.mark.parametrize("change", [
    {"verdict_stage": "provisional"}, {"verdict_value": None},
    {"verdict_value": float("inf")}, {"verdict_date": None},
    {"verdict_date": "2026-12-06"}, {"verdict_date": "2026-12-14"},
    {"verdict_date": "2026-12-0x"},
])
def test_missing_provisional_early_and_future_values_never_count(tmp_path, change):
    cfg = Config(vault_dir=tmp_path)
    append_entries(cfg.memory_path, [replace(DONE, **change)])
    text = render_improvement_review(cfg, DAY)
    assert "実施 1件" in text and "未判定" in text
    assert "3.5" not in text and "目標達成" not in text


def test_only_one_actionable_candidate_in_the_window(tmp_path):
    cfg = Config(vault_dir=tmp_path)
    append_entries(cfg.memory_path, [
        MemoryEntry("KZN-20261206-001", "2026-12-06", "古い候補"),
        MemoryEntry("KZN-20261207-001", "2026-12-07", "控え候補"),
        MemoryEntry("KZN-20261211-001", "2026-12-11", "試す候補"),
        MemoryEntry("KZN-20261212-001", "2026-12-12", "見送り", decision={
            "choice": "skip", "date": "2026-12-13",
        }),
        MemoryEntry("KZN-20261213-001", "2026-12-13", "既に目標達成", verdict="pass",
                    verdict_date="2026-12-13", verdict_value=1),
        MemoryEntry("KZN-20261214-001", "2026-12-14", "未来の候補"),
        replace(DONE, id="KZN-20261209-001", action="未来の実施", done_date="2026-12-14"),
    ])
    text = render_improvement_review(cfg, DAY)
    assert "試す候補" in text and "KZN-20261211-001" in text
    assert all(term not in text for term in ("古い候補", "控え候補", "見送り", "既に目標達成", "未来"))


def test_experiment_uses_only_measured_days_in_window_and_respects_start(tmp_path):
    cfg = Config(vault_dir=tmp_path)
    cfg.experiments_path.mkdir(parents=True)
    body = """---
title: まとめてレビュー
date: 2026-12-09
metric: context_switches
target: <= 5
---
| 2026-12-06 | 999 |
| 2026-12-08 | 777 |
| 2026-12-09 | 0 |
| 2026-12-13 | 7 |
| 2026-12-14 | 888 |
"""
    (cfg.experiments_path / "trial.md").write_text(body, encoding="utf-8")
    (cfg.experiments_path / "future.md").write_text(
        body.replace("まとめてレビュー", "未来の実験").replace("date: 2026-12-09", "date: 2026-12-14"),
        encoding="utf-8",
    )
    (cfg.experiments_path / "empty.md").write_text(
        body.partition("|")[0].replace("まとめてレビュー", "未計測の実験"), encoding="utf-8",
    )
    before = _files(tmp_path)
    text = render_improvement_review(cfg, DAY)
    assert "まとめてレビュー" in text and "観測2日中1日" in text
    assert "未計測の実験" in text and "未判定" in text
    assert "未来" not in text
    assert _files(tmp_path) == before
