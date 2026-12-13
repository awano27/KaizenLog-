"""Local work commands. Only explicit --write operations change files."""

from __future__ import annotations

import argparse
from datetime import date, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from .config import Config
from .human_input import HumanOperation, load_human_day
from .improvement_review import render_improvement_review
from .work_history import load_work_history
from .work_service import finish_operation, resume_operation, save_work


def add_work_parser(sub) -> None:
    work = sub.add_parser("work", help="案件の記録・再開・改善の振り返り")
    commands = work.add_subparsers(dest="work_command", required=True)
    finish = commands.add_parser("finish", help="成果と次の一手を日誌・日報へ")
    finish.add_argument("--outcome", default="", help="今日の成果")
    finish.add_argument("--next", default="", dest="next_action", help="次回の一手")
    resume = commands.add_parser("resume", help="前回の続きの表示・再開記録")
    history = commands.add_parser("history", help="案件履歴を表示")
    review = commands.add_parser("review", help="直近7日の改善と自分のルールを表示")
    keep = commands.add_parser("keep", help="自分のルールを保存")
    keep.add_argument("text", help="今後も続けたい工夫")
    for command in (finish, resume, history, review, keep):
        command.add_argument("--date", type=date.fromisoformat, help="対象日 YYYY-MM-DD")
    for command in (finish, resume, history):
        command.add_argument("--project", help="案件名（完全一致）")
    for command in (finish, resume, keep):
        command.add_argument("--write", action="store_true", help="確認した内容を保存する")


def run_work(cfg: Config, args: argparse.Namespace) -> int:
    day = args.date or datetime.now(ZoneInfo(cfg.timezone)).date()
    human = load_human_day(cfg, day)
    action = args.work_command
    project = args.project.strip() if getattr(args, "project", None) is not None else None
    if action == "finish":
        if not args.outcome.strip() and not args.next_action.strip():
            print("--outcome または --next が必要です。")
            return 2
        op = finish_operation(day, project or "", args.outcome, args.next_action)
        print(f"{day}　{project or '案件未指定'}（同日・同案件の2項目を更新）")
        print(f"成果　{args.outcome.strip() or '未記入'}\n次回　{args.next_action.strip() or '未記入'}")
    elif action == "keep":
        if not args.text.strip():
            print("ルールを入力してください。")
            return 2
        op = HumanOperation(f"rule-{uuid4().hex}", day, "personal_rule", {"text": args.text.strip()}, None, None)
        print(f"{day}　自分のルール　{args.text.strip()}")
    else:
        history = load_work_history(cfg, day, current=human)
        if action == "history":
            print(history.render(project))
            return 0
        for warning in history.warnings:
            print(warning)
        if action == "review":
            print(render_improvement_review(cfg, day))
            print("自分のルール\n" + (history.render_rules() or "まだ登録がありません。"))
            return 0
        choices = [item for item in history.pending() if project is None or item.project == project]
        if not choices:
            print("再開できる予定はありません。")
            return 2 if args.write else 0
        for item in choices:
            print(f"{item.day}　{item.project or '案件未指定'}")
            print(f"前回　{item.outcome or '成果の記入なし'}\n次回　{item.next_action}")
        if args.write and len(choices) != 1:
            print("再開する案件を --project で1件指定してください。")
            return 2
        op = resume_operation(day, choices[0])
    if not args.write:
        print("プレビューのみ。保存する場合は --write を付けてください。")
        return 0
    result = save_work(cfg, op, expected_revision=human.revision)
    print(result.reason)
    if result.report:
        print(result.report)
    return 0 if result.status in {"saved", "idempotent"} else 1
