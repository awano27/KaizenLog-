"""Fictional verification, revision binding, privacy and local draft acceptance."""

import socket
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from kaizenlog.config import Config, PrivacyConfig
from kaizenlog.work_drafts import check_sources, make_drafts, masking_reason, snapshot
from kaizenlog.workspace import Board, Conflict

START = datetime(2026, 12, 11, 10, 20, tzinfo=ZoneInfo("Asia/Tokyo"))
ISSUE = "Excelで会員番号の先頭ゼロが消える"
REQUEST = "CSV内の値とExcelの読み込み方法を切り分けてください"
FOLLOW = "まずCSVをテキストで開き、会員番号が元データと一致しているか確認する"


@pytest.fixture
def board(tmp_path):
    return Board(Config(vault_dir=tmp_path), now=lambda: START)


def record_csv(board):
    path = board.cfg.vault_dir / "orders.csv"
    path.write_text("会員番号,氏名\n00127,見本 太郎\n", encoding="utf-8-sig")
    task = board.create(
        "CSVの表示を確認",
        project="受注管理",
        path=path,
        ai_report="AIから全テスト合格の報告",
        next_step="Excelで表示を確かめる",
    )
    task = board.add_check(task, "氏名が読めるか")
    task = board.add_check(task, "先頭のゼロ")
    return board.review(
        task,
        task.checks[0].id,
        "confirmed",
        observed="Excelで氏名を読めた",
        result="CSVの氏名の文字化けは解消",
        share=True,
    )


def issue(board, task):
    return board.review(
        task,
        task.checks[1].id,
        "investigate",
        observed="元の値「00127」がExcelでは「127」",
        result=ISSUE,
        request=REQUEST,
        follow_up=FOLLOW,
        share=True,
    )


def test_meeting_restart_and_four_distinct_outputs_without_network(board, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("No model, local HTTP service or activity tracker is required")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket, "getaddrinfo", offline)
    before = record_csv(board)
    same_project = board.create("見積書の出力", project="受注管理")
    other = board.create("別の作業", project="別案件")
    now = START + timedelta(minutes=40)
    board = Board(board.cfg, now=lambda: now)
    assert board.tasks() == (other, same_project, before)
    active = board.resume(before)
    assert active.status == "active"
    assert [c.state for c in active.checks] == ["confirmed", "pending"]
    assert active.ai_report and active.checks[0].observed == "Excelで氏名を読めた"
    assert board.tasks()[0].target.endswith("orders.csv")
    task = issue(board, active)
    assert [c.state for c in task.checks] == ["confirmed", "investigate"]
    assert task.status != "done"
    with pytest.raises(ValueError):
        board.complete(task)
    report = make_drafts(board, task)
    assert len({report.daily, report.request, report.handoff, report.history}) == 4
    assert "CSVの氏名の文字化けは解消" in report.daily
    assert ISSUE in report.daily and "調査" in report.daily
    assert REQUEST in report.request and "解消" in report.request
    assert report.handoff.startswith(FOLLOW)
    assert "受注管理" in report.history and "見積書の出力" in report.history
    assert "別の作業" not in report.history
    assert "10:20" in report.history and "11:00" in report.history
    for shared in (report.daily, report.request):
        for private in ("00127", "127", "見本 太郎", "全テスト合格", "orders.csv", str(board.cfg.vault_dir)):
            assert private not in shared
    assert not board.cfg.stats_path.exists() and not board.cfg.daily_notes_path.exists()
    assert snapshot(board).today_counts == (1, 1)


def test_correction_reset_cancel_and_explicit_completion(board):
    task = issue(board, record_csv(board))
    check_id = task.checks[1].id
    old = make_drafts(board, task)
    task = board.review(task, check_id, "confirmed", result="番号は5桁のまま表示", share=True)
    report = make_drafts(board, task)
    assert "5桁" in report.daily and ISSUE not in report.daily
    assert REQUEST not in report.request and "切り分け" not in report.request
    assert FOLLOW not in report.handoff
    assert task.status != "done"
    with pytest.raises(Conflict):
        check_sources(board, old)
    task = board.review(task, check_id, "pending")
    check = task.checks[1]
    assert not check.observed and not check.result and not check.checked_at
    report = make_drafts(board, task)
    assert "5桁" not in report.daily + report.request
    assert "先頭のゼロ" in report.handoff
    assert "未確認" in report.request
    assert "取消" in report.history
    assert snapshot(board).today_counts == (1, 0)
    with pytest.raises(ValueError):
        board.complete(task)
    task = board.review(task, check_id, "confirmed")
    assert board.review(task, check_id, "confirmed") == task
    done = board.complete(task)
    assert done.status == "done"
    assert board.tasks()[0] == done
    with pytest.raises(ValueError):
        board.review(done, check_id, "investigate")
    task = board.reopen(done)
    corrected = board.review(task, check_id, "investigate", result="再現あり")
    assert corrected.checks[0].state == "confirmed"
    assert corrected.checks[1].state == "investigate"


def test_changed_file_never_contributes_as_current_or_gains_old_verdict(board):
    task = issue(board, record_csv(board))
    target = Path(task.target)
    old = make_drafts(board, task)
    target.write_text("changed", encoding="utf-8")
    with pytest.raises(Conflict):
        check_sources(board, old)
    view = snapshot(board)
    assert view.today_counts == (0, 0)
    assert view.state(task) == "changed"
    assert all(c.state == "pending" for c in view.checks(task))
    after = make_drafts(board, task)
    assert "解消" not in after.daily + after.request
    assert "変更" in after.handoff
    with pytest.raises(Conflict):
        board.review(task, task.checks[1].id, "confirmed")
    task = board.attach(task, target)
    assert all(c.state == "pending" and not c.result and not c.observed for c in task.checks)
    task = board.review(task, task.checks[1].id, "confirmed")
    moved = target.rename(target.with_name("new.csv"))
    assert snapshot(board).state(task) == "missing"
    assert snapshot(board).today_counts == (0, 0)
    task = board.attach(task, moved)
    assert all(c.state == "pending" for c in task.checks)
    assert any(c.state == "investigate" for r in board.history(task.id) for c in r.checks)


def test_next_day_report_does_not_move_yesterdays_result(board):
    task = record_csv(board)
    tomorrow = Board(board.cfg, now=lambda: START + timedelta(days=3))
    task = issue(tomorrow, tomorrow.resume(task))
    assert snapshot(tomorrow).today_counts == (0, 1)
    drafts = make_drafts(tomorrow, task)
    assert "解消" not in drafts.daily and ISSUE in drafts.daily
    assert "解消" in drafts.request
    assert "受注管理" in drafts.history


def test_change_sharing_and_followup_does_not_move_check_to_another_day(board):
    task = issue(board, record_csv(board))
    later = Board(board.cfg, now=lambda: START + timedelta(days=3))
    for c in task.checks:
        task = later.review(
            task,
            c.id,
            c.state,
            observed=c.observed,
            result=c.result,
            share=not c.share,
            follow_up="次の確認手順",
            request="調査してください",
        )
    assert snapshot(later).today_counts == (0, 0)
    assert all(c.checked_at == START.isoformat() for c in task.checks)
    assert task.updated_at == START + timedelta(days=3)


def test_task_next_step_survives_all_checks_and_mixed_sharing(board):
    task = record_csv(board)
    task = board.review(task, task.checks[1].id, "confirmed", result="非公開の内容")
    task = board.edit(task, next_step="利用担当者に結果を共有する")
    drafts = make_drafts(board, task)
    assert "非公開の内容" not in drafts.request and "2件" in drafts.request
    assert task.next_step in drafts.handoff
    task = issue(board, task)
    assert task.next_step in make_drafts(board, task).handoff


def test_private_text_is_not_implicitly_shared(board):
    secret = "架空氏名・見本 花子"
    task = board.create(secret, project=secret, ai_report="修正完了", progress="pytestを実行した")
    task = board.add_check(task, "PDFの改ページ")
    assert snapshot(board).today_counts == (0, 0)
    task = board.review(
        task,
        task.checks[0].id,
        "investigate",
        observed="mail@example.test",
        result=secret,
        request=secret,
        follow_up="レイアウトを比較",
    )
    private = make_drafts(board, task)
    for text in (private.daily, private.request):
        assert secret not in text and "mail@" not in text and "修正完了" not in text
        assert "PDFの改ページ" not in text and "pytest" not in text
    assert private.handoff.startswith("レイアウトを比較")
    assert "調査" in private.daily
    assert "CSV" not in private.daily + private.handoff + private.request


def test_nonshared_issues_expose_one_count_without_inventing_an_action(board):
    task = board.create("調査")
    for label in ("帳票", "入金"):
        task = board.add_check(task, label)
        task = board.review(task, task.checks[-1].id, "investigate", result=label, request=label)
    drafts = make_drafts(board, task)
    assert "2件" in drafts.daily and "2件" in drafts.request
    assert drafts.daily == "要調査 2件。"
    assert drafts.request == "要調査の項目が2件あります。"
    assert "入金" not in drafts.request + drafts.daily


def test_waiting_for_an_answer_does_not_promise_a_new_investigation(board):
    task = board.add_check(board.create("見積書"), "値引き")
    task = board.review(
        task,
        task.checks[0].id,
        "investigate",
        result="値引きの承認を確認中",
        follow_up="自分だけの予定",
        share=True,
    )
    drafts = make_drafts(board, task)
    for text in (drafts.daily, drafts.request):
        assert text.endswith("値引きの承認を確認中。")
        assert "原因" not in text and "自分だけ" not in text
    assert "自分だけの予定" in drafts.handoff


def test_observation_can_be_saved_without_a_verdict_or_shared_text(board):
    task = board.add_check(board.create("帳票の改ページ", ai_report="修正済み"), "用紙の境界で切れないか")
    check_id = task.checks[0].id
    evidence = "テストコマンドを実行した。印刷結果はまだ見ていない"
    task = board.review(task, check_id, "pending", observed=evidence, result="誤って合格", share=True)
    (check,) = Board(board.cfg).tasks()[0].checks
    assert check.observed == evidence
    assert check.state == "pending" and not check.result and not check.share and not check.checked_at
    assert snapshot(board).today_counts == (0, 0)
    drafts = make_drafts(board, task)
    assert evidence in drafts.handoff and evidence not in drafts.daily + drafts.request
    assert "合格" not in drafts.daily + drafts.request and "未確認" in drafts.request
    with pytest.raises(ValueError):
        board.complete(task)
    task = board.review(task, check_id, "confirmed", observed=evidence, result="印刷できた")
    task = board.review(task, check_id, "pending")
    history = make_drafts(board, task).history
    assert "観測メモ" in history and "印刷できた" in history and "取消" in history
    assert not task.checks[0].observed


def test_observation_is_bound_to_current_file_version(board):
    task = record_csv(board)
    key = task.checks[1].id
    Path(task.target).write_text("changed", encoding="utf-8")
    with pytest.raises(Conflict):
        board.review(task, key, "pending", observed="表示を見た")
    assert board.tasks() == (task,)


@pytest.mark.parametrize(
    "secret",
    [
        r"C:\Users\Fake Name\billing\orders.csv",
        "/home/alice/private/file",
        r"\\host\share\doc",
        "name@example.org",
        "00127",
        "Bearer testSecret",
        "key=secret",
        "080-1234-5678",
        "限定先の社名",
    ],
)
def test_even_approved_fields_keep_sensitive_values_out(tmp_path, secret):
    board = Board(Config(vault_dir=tmp_path, privacy=PrivacyConfig(redact_patterns=["限定先の社名"])))
    task = board.add_check(board.create("PDF"), "表紙")
    task = board.review(
        task,
        task.checks[0].id,
        "investigate",
        result=f"改ページのずれ {secret}",
        request=f"調査のお願い {secret}",
        share=True,
    )
    report = make_drafts(board, task)
    assert secret not in report.daily + report.request
    assert "billing" not in report.daily + report.request


@pytest.mark.parametrize(
    "raw, reason",
    [
        ("00127", "数字"),
        ("１２３", "数字"),
        ("mail@example.test", "メール"),
        (r"C:\private", "パス"),
        ("Bearer testSecret", "認証"),
        ("社内用の言葉", "設定"),
    ],
)
def test_mask_explains_the_reason_without_repeating_the_value(raw, reason):
    assert reason in masking_reason(raw)
    assert raw not in masking_reason(raw)


def test_unrelated_or_untrusted_edits_cannot_change_an_item(board):
    task = record_csv(board)
    with pytest.raises(ValueError):
        board.review(task, "no-such-check", "confirmed")
    with pytest.raises(ValueError):
        board.review(task, task.checks[0].id, "passed")
    with pytest.raises(Conflict):
        board.review(replace(task, title="別の作業"), task.checks[0].id, "investigate")
    with pytest.raises(Conflict):
        make_drafts(board, replace(task, title="別の作業"))
    assert board.tasks() == (task,)
    removed = board.remove_check(task, task.checks[0].id)
    assert len(removed.checks) == 1
    assert "解消" not in make_drafts(board, removed).daily


def test_report_is_daily_but_ai_request_and_history_are_scoped(board):
    first = board.add_check(board.create("請求書"), "帳票レイアウト")
    first = board.review(first, first.checks[0].id, "confirmed", result="レイアウトを確認", share=True)
    other = board.add_check(board.create("ネットワーク設定"), "応答")
    board.review(other, other.checks[0].id, "investigate", result="通信が遅い", share=True)
    report = make_drafts(board, first)
    assert "通信が遅い" in report.daily and "レイアウトを確認" in report.daily
    assert "通信が遅い" not in report.request and "ネットワーク設定" not in report.history
    assert "レイアウトを確認" in report.request
    check_sources(board, report)
