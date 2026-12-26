"""Sharing is opt-in. The editor previews the same text it later generates."""

from datetime import timedelta

import pytest

from kaizenlog import work_sample
from kaizenlog.config import Config, PrivacyConfig
from kaizenlog.work_drafts import make_drafts
from kaizenlog.work_forms import CheckEditor
from kaizenlog.workspace import Board
from tests import test_workspace_home

desktop = test_workspace_home.desktop
settle = test_workspace_home.settle


def _fill(field, text):
    field.delete(0, "end")
    field.insert(0, text)


def _preview(editor):
    return editor.preview.get("1.0", "end-1c")


@pytest.mark.parametrize("allow", [False, True])
def test_sample_and_own_work_always_use_the_same_shared_text(desktop, tmp_path, allow):
    view, _ = desktop
    home = view.workspace
    view.show_setup_entry()
    home.try_sample_button.invoke()
    settle(home)
    home.check_buttons[home.example_id].invoke()
    editor = home.editor
    editor.example_button.invoke()
    assert not editor.share.get()
    if allow:
        editor.share_box.invoke()
    editor.save_button.invoke()
    settle(home)
    own = Board(Config(vault_dir=tmp_path / "regular"))
    own.cfg.vault_dir.mkdir()
    key = work_sample.seed(own)
    task = own.review(
        own.tasks()[0],
        key,
        "investigate",
        observed=work_sample.OBSERVED,
        result=work_sample.RESULT,
        request=work_sample.REQUEST,
        follow_up=work_sample.FOLLOW_UP,
        share=allow,
    )
    generated = make_drafts(own, task)
    home.draft_buttons["request"].invoke()
    settle(home)
    draft = home.drafts
    for tab in ("daily", "request"):
        draft.tabs[tab].invoke()
        assert draft.value() == getattr(generated, tab)
        assert "00127" not in draft.value() and "127" not in draft.value()
        assert (work_sample.RESULT in draft.value()) == allow
        assert (work_sample.REQUEST in draft.value()) == (allow and tab == "request")
    draft.win.destroy()


def test_preview_tracks_text_masking_consent_and_saved_wording(desktop, tmp_path):
    home = desktop[0].workspace
    cfg = Config(vault_dir=tmp_path, privacy=PrivacyConfig(redact_patterns=["架空の社名"]))
    board = Board(cfg)
    task = board.add_check(board.create("作業名"), "印刷を試す")
    home.start(cfg)
    settle(home)
    home.check_buttons[task.checks[0].id].invoke()
    editor = home.editor
    editor.radios["investigate"].invoke()
    _fill(editor.observed, "会員番号00127は127に見える")
    _fill(editor.follow_up, "自分用の引き継ぎ")
    assert "この項目は件数のみ" in editor.explanation["text"]
    assert not editor.share.get()
    editor.share_box.invoke()
    _fill(editor.result, "会員番号00127の表示")
    _fill(editor.request, "架空の社名の列を調べてほしい")
    preview = _preview(editor)
    assert preview.count("［非表示］") >= 2
    assert "00127" not in preview and "架空の社名" not in preview
    assert "例" in editor.explanation["text"] and "数字" in editor.explanation["text"]
    assert "設定した非表示条件" in editor.explanation["text"]
    _fill(editor.result, "先頭ゼロが消える")
    _fill(editor.request, "  読み込み方を比較してください  ")
    preview = _preview(editor)
    assert "先頭ゼロが消える。" in preview
    assert "読み込み方を比較してください。" in preview
    assert "00127" not in preview and "自分用の引き継ぎ" not in preview
    editor.share_box.invoke()
    assert "先頭ゼロ" not in _preview(editor)
    editor.share_box.invoke()
    editor.save_button.invoke()
    settle(home)
    drafts = make_drafts(board, home.selected)
    for text in (drafts.daily, drafts.request):
        assert text in preview
        assert "00127" not in text and "自分用の引き継ぎ" not in text
    assert "読み込み方を比較" not in drafts.daily


def test_trying_another_verdict_does_not_discard_ongoing_input(desktop, tmp_path):
    home = desktop[0].workspace
    cfg = Config(vault_dir=tmp_path)
    board = Board(cfg)
    task = board.add_check(board.create("対象"), "合計の一致")
    home.start(cfg)
    settle(home)
    home.check_buttons[task.checks[0].id].invoke()
    e = home.editor
    _fill(e.observed, "照合中に入力した観測")
    e.radios["investigate"].invoke()
    e.share_box.invoke()
    _fill(e.result, "差がある")
    _fill(e.request, "比較してほしい")
    e.radios["confirmed"].invoke()
    assert not e.share.get() and not e.result.get()
    assert e.observed.get() == "照合中に入力した観測"
    e.radios["investigate"].invoke()
    assert not e.share.get() and e.result.get() == "差がある"
    assert e.request.get() == "比較してほしい"
    e.win.destroy()
    assert board.tasks() == (task,)


def test_unreadable_redaction_settings_allow_only_private_work(desktop, tmp_path):
    home = desktop[0].workspace
    cfg = Config(vault_dir=tmp_path, privacy=PrivacyConfig(redact_patterns=["["]))
    board = Board(cfg)
    task = board.add_check(board.create("確認"), "出力した文書")
    home.start(cfg)
    settle(home)
    home.check_buttons[task.checks[0].id].invoke()
    e = home.editor
    e.radios["confirmed"].invoke()
    e.share_box.invoke()
    _fill(e.result, "共有設定で止める文面")
    e.save_button.invoke()
    assert not _preview(e)
    assert "設定" in e.explanation["text"]
    assert board.tasks() == (task,)
    e.share_box.invoke()
    e.save_button.invoke()
    settle(home)
    (item,) = board.tasks()[0].checks
    assert not item.share and item.result == "共有設定で止める文面"


def test_reopening_saved_input_can_withdraw_consent_without_losing_work(desktop, tmp_path):
    home = desktop[0].workspace
    cfg = Config(vault_dir=tmp_path)
    board = Board(cfg)
    task = board.add_check(board.create("入力後"), "表紙の改行")
    task = board.review(task, task.checks[0].id, "confirmed", result="表紙に改行はない", share=True)
    home.start(cfg)
    settle(home)
    e = CheckEditor(home, task, task.checks[0])
    assert "表紙に改行はない。" in _preview(e)
    e.share_box.invoke()
    assert "表紙" not in _preview(e)
    e.save_button.invoke()
    settle(home)
    (item,) = home.selected.checks
    assert not item.share and item.result == task.checks[0].result
    assert item.checked_at == task.checks[0].checked_at
    drafts = make_drafts(board, home.selected)
    assert "表紙" not in drafts.daily + drafts.request


def test_edit_keeps_consent_but_new_verdict_or_recheck_needs_it_again(desktop, tmp_path):
    home = desktop[0].workspace
    cfg = Config(vault_dir=tmp_path)
    today = Board(cfg).now()
    board = Board(cfg, now=lambda: today - timedelta(days=1))
    task = board.add_check(board.create("私用"), "値引きを照合")
    task = board.review(
        task,
        task.checks[0].id,
        "investigate",
        share=True,
        result="昨日までの結果",
        observed="昨日の観測",
        request="昨日の依頼",
    )
    home.start(cfg)
    settle(home)
    edit = CheckEditor(home, task, task.checks[0])
    assert "訂正" in edit.win.title() and edit.share.get()
    assert task.checks[0].checked_at[:10] in _preview(edit)
    edit.radios["confirmed"].invoke()
    assert not edit.share.get() and not edit.result.get() and not edit.observed.get()
    edit.share_box.invoke()
    assert "昨日" not in _preview(edit)
    edit.win.destroy()
    retry = CheckEditor(home, task, task.checks[0], recheck=True)
    assert "再確認" in retry.win.title()
    assert not retry.share.get() and retry.state.get() == "investigate"
    assert "昨日の依頼" not in _preview(retry)
    assert str(retry.radios["pending"]["state"]) == "disabled"
    retry.save_button.invoke()
    settle(home)
    assert home.view.today_counts == (0, 1)
    assert not home.selected.checks[0].share
    assert "昨日" not in make_drafts(board, home.selected).request


def test_new_memo_can_be_cancelled_or_saved_as_verdict_only(desktop, tmp_path):
    home = desktop[0].workspace
    cfg = Config(vault_dir=tmp_path)
    task = Board(cfg).create("見積書の合計をチェック")
    home.start(cfg)
    settle(home)
    editor = CheckEditor(home, task, None)
    editor.save_button.invoke()
    assert "判定" in editor.explanation["text"]
    editor.win.destroy()
    assert Board(cfg).tasks() == (task,)
    editor = CheckEditor(home, task, None)
    editor.radios["confirmed"].invoke()
    editor.save_button.invoke()
    settle(home)
    (item,) = home.selected.checks
    assert item.label == task.title and item.state == "confirmed"
    assert not item.share and not item.observed and not item.result
    assert home.selected.revision == task.revision + 1
