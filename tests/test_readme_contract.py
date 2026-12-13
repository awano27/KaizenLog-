from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
LOCAL_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
HTML_IMG_SRC_RE = re.compile(r"<img\b[^>]*\bsrc\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)


def _local_targets(text: str) -> list[str]:
    return [*LOCAL_LINK_RE.findall(text), *HTML_IMG_SRC_RE.findall(text)]


def test_readme_tells_the_current_improvement_loop_story():
    text = README.read_text(encoding="utf-8")
    for required in (
        "今日の成果と次の一手",
        "本人のメモだけで",
        "案件履歴",
        "自分のルール",
        "kaizenlog prompts --roi",
        "`handoff`、`coach`、`abtest`",
        "未判定",
        "最大1件",
    ):
        assert required in text
    assert "Local Preview" not in text
    assert "実測で調教" not in text


def test_readme_local_targets_exist():
    text = README.read_text(encoding="utf-8")
    missing: list[str] = []
    for raw in _local_targets(text):
        target = raw.strip().split(maxsplit=1)[0]
        if target.startswith(("http://", "https://", "#", "mailto:")):
            continue
        path_text = unquote(target.split("#", 1)[0])
        if path_text and not (ROOT / path_text).resolve().exists():
            missing.append(target)
    assert missing == []


def test_packaged_landing_assets_exist_and_readme_images_resolve():
    text = README.read_text(encoding="utf-8")
    sources = HTML_IMG_SRC_RE.findall(text)
    local_sources = [
        source for source in sources if not source.startswith(("http://", "https://"))
    ]
    expected = {
        "./assets/readme/hero.svg",
        "./assets/readme/slide-overview.png",
        "./assets/readme/section-start.svg",
        "./assets/readme/slide-pipeline.png",
        "./assets/readme/section-loop.svg",
        "./assets/readme/slide-benefits.png",
    }

    for source in expected.union(local_sources):
        assert (ROOT / unquote(source)).resolve().is_file()


def test_readme_enforces_current_runtime_and_coach_boundaries():
    text = README.read_text(encoding="utf-8")
    for required in (
        "`run` は日誌生成と改善提案を続けて実行します。",
        '`backend = "none"` で `advise` を実行するとエラー',
        "1〜3件の候補",
        "設定した endpoint。ローカル・リモートのどちらも指定可能",
        "通常の `coach` は提案ファイルと diff を作成します。管理対象の coach 区間へ書き込むのは `coach --apply <proposal-file>` だけです。",
        "`kaizenlog status` はこの端末のローカル運用 ledger を優先して読みます。",
        "ボールト内の `runs.jsonl` は既存環境との互換エクスポートです。",
        "Scheduled Tasks を自動修復することはありません。",
    ):
        assert required in text

    for forbidden in (
        "LLMバックエンドが`none`なら、Activity Logだけを生成して提案はスキップします。",
        "runが提案をスキップします",
        "設定したローカルAPIへ送信",
        "openai-compatibleは常にローカル",
        "coachは提案を自動適用",
        "coach --applyなしで書き込む",
    ):
        assert forbidden not in text


def test_readme_keeps_m365_as_an_unimplemented_plan():
    text = README.read_text(encoding="utf-8")
    section = next(line for line in text.splitlines() if "M365 Copilot 改善アシスト" in line)
    assert "M365 Copilot 改善アシストは未実装です" in section
    assert "Microsoft Graph・テナント連携、会話の自動取得、自動送信、カスタム指示の自動変更には対応していません" in section
    for forbidden in (
        "M365 Copilot改善アシストは実装済みです。",
        "会話の自動取得に対応しています。",
        "Microsoft Graph／テナント連携に対応しています。",
        "自動送信に対応しています。",
        "カスタム指示の自動変更に対応しています。",
    ):
        assert forbidden not in section


def test_readme_svg_assets_are_well_formed_and_self_contained():
    for name in ("hero.svg", "section-start.svg", "section-loop.svg"):
        path = ROOT / "assets" / "readme" / name
        ET.parse(path)
        text = path.read_text(encoding="utf-8")
        for forbidden in (
            "<foreignObject",
            "<script",
            "@font-face",
            "<image",
            'href="http://',
            'href="https://',
        ):
            assert forbidden not in text


def test_readme_covers_manual_work_and_optional_activitywatch():
    text = README.read_text(encoding="utf-8")
    for required in (
        "PC の自動計測を使う場合のみ",
        "日誌・日報を保存",
        "空欄を含む2項目を差し替えます",
        "ここから再開",
        "完了や指標達成は別に確認します",
        "未計測を0分にはしません",
        "その外側の手書き本文は保持します",
        "勤務時間・集中力・生産性・目標達成の判定ではありません",
        "スマートフォン・他端末・離席中の行動は既定では測りません",
        "架空の例",
    ):
        assert required in text
    commands = re.findall(r"^kaizenlog work (\w+)(.*)$", text, flags=re.MULTILINE)
    assert {name for name, _ in commands} == {"finish", "resume", "history", "review", "keep"}
    assert all("--write" not in args for _, args in commands)
    assert "保存する行にだけ `--write`" in text
    for forbidden in (
        "Activity Logは勤務時間です",
        "スマートフォンの行動も記録します",
        "振り返りを自動生成します",
        "AIが明日の目標を決めます",
        "日誌の作成にはLLMが必須です",
    ):
        assert forbidden not in text
