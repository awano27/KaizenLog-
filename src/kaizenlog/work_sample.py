"""Fictional example for the temporary sample workspace only."""

from pathlib import Path

from .workspace import Board

OBSERVED = "CSVをExcelで開くと、会員番号「00127」が「127」と表示されます。"
RESULT = "Excelで会員番号の先頭ゼロが消える"
REQUEST = "CSV内の値とExcelの読み込み方法を切り分けてください。"
FOLLOW_UP = "まずCSVをテキストで開き、会員番号が元データと一致しているか確認する。"


def seed(board: Board) -> str:
    path = Path(board.cfg.vault_dir) / "orders.csv"
    path.write_text("会員番号,氏名\n00127,見本 太郎\n", encoding="utf-8-sig")
    task = board.create(
        "CSVの表示を確認",
        project="受注管理",
        path=path,
        ai_report="CSV出力時の氏名の文字化けを修正しました。",
    )
    task = board.add_check(task, "氏名が正しく読めるか")
    task = board.review(
        task,
        task.checks[0].id,
        "confirmed",
        observed="Excelで氏名を読めた",
        result="CSVの氏名の文字化けは解消",
        share=True,
    )
    task = board.add_check(task, "会員番号の先頭ゼロがExcelでも残るか")
    return task.checks[1].id
