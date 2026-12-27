"""Regression cases for focus changes, writes and task selection on the real Tk home."""

from datetime import timedelta
from threading import Event
from types import SimpleNamespace

import pytest

from kaizenlog import work_files
from kaizenlog.config import Config
from kaizenlog.workspace import Board
from tests import test_workspace_home

desktop = test_workspace_home.desktop
settle = test_workspace_home.settle


def test_memo_cancel_then_review_and_pause_one_job(desktop, tmp_path):
    home = desktop[0].workspace
    home.start(Config(vault_dir=tmp_path))
    settle(home)
    assert home.search.winfo_manager()
    home.memo.insert(0, "見積書の合計をチェック")
    home.save_button.invoke()
    settle(home)
    job = home.selected
    home.resume_button.invoke()
    settle(home)
    home.memo_check_button.invoke()
    home.editor.win.destroy()
    settle(home)
    assert not home.selected.checks and len(home.board.tasks()) == 1
    home.pause_entry.insert(0, "次は値引き後の合計を原票と照合")
    home.refresh()
    settle(home)
    assert home.pause_entry.get().startswith("次は")
    home.resume_button.invoke()
    settle(home)
    assert home.selected.status == "paused" and home.selected.next_step.startswith("次は")
    assert home.selected.id == job.id
    home.resume_button.invoke()
    settle(home)
    home.memo_check_button.invoke()
    home.editor.radios["confirmed"].invoke()
    home.editor.save_button.invoke()
    home.editor.save_button.invoke()
    settle(home)
    (saved,) = Board(home.board.cfg).tasks()
    assert len(saved.checks) == 1 and saved.checks[0].label == job.title and saved.id == job.id
    assert home.view.today_counts == (1, 0)


def test_whole_list_has_separate_filters_for_older_issues_and_versions(desktop, tmp_path):
    home = desktop[0].workspace
    board = Board(Config(vault_dir=tmp_path))
    then = board.now() - timedelta(days=3)
    older = Board(board.cfg, now=lambda: then)
    issue = older.add_check(older.create("見積"), "宛名が正しいか")
    issue = older.review(issue, issue.checks[0].id, "investigate", follow_up="部署名を聞く")
    path = tmp_path / "出力.csv"
    path.write_bytes(b"before")
    doc = older.add_check(older.create(path=path), "以前のファイル")
    doc = older.review(doc, doc.checks[0].id, "confirmed")
    path.write_bytes(b"after")
    waiting = older.add_check(older.create("月次"), "数量の照合")
    for i in range(13):
        board.create(f"別件 {i}")
    home.start(board.cfg)
    settle(home)
    assert home.view.today_counts == (0, 0)
    for kind, target in (("pending", waiting), ("file", doc), ("investigate", issue)):
        button = home.filter_buttons[kind]
        assert "1" in button["text"]
        button.invoke()
        settle(home)
        assert home.selected == target
        assert len(home.list.body.winfo_children()) == 1
    assert "前日" in home.filter_buttons["investigate"]["text"]
    home.resume_button.invoke()
    settle(home)
    key = issue.checks[0].id
    assert home.check_buttons[key]["text"] == "調査結果を記録"
    home.correction_buttons[key].invoke()
    editor = home.editor
    editor.observed.insert(0, "部署を確認")
    editor.save_button.invoke()
    settle(home)
    assert home.view.today_counts == (0, 0)
    home.check_buttons[key].invoke()
    home.editor.radios["confirmed"].invoke()
    home.editor.save_button.invoke()
    settle(home)
    assert home.view.today_counts == (1, 0)
    assert home.selected.id == issue.id and home.selected.event == "recheck"


def file_task(desktop, tmp_path, *, changed=False):
    home = desktop[0].workspace
    board = Board(Config(vault_dir=tmp_path))
    path = tmp_path / "会員.csv"
    path.write_bytes(b"id\n00127")
    task = board.add_check(board.create("CSVを照合する", path=path), "行数が一致するか")
    task = board.review(task, task.checks[0].id, "confirmed", observed="原本と一致")
    if changed:
        path.write_bytes(b"id\n00127\n00456")
    home.start(board.cfg)
    settle(home)
    return home, task, path


@pytest.mark.parametrize("action", ["pause", "finish", "attach", "conflict"])
def test_first_action_after_switching_apps_is_never_silently_lost(desktop, tmp_path, monkeypatch, action):
    home, task, _ = file_task(desktop, tmp_path, changed=action == "attach")
    if action in ("pause", "conflict"):
        home.resume_button.invoke()
        settle(home)
        task = home.selected
        home.pause_entry.insert(0, "次の手順")
    confirmations = []

    def yes(*args, **kwargs):
        confirmations.append(True)
        return True

    monkeypatch.setattr("tkinter.messagebox.askyesno", yes)
    if action == "conflict":
        updated = Board(home.board.cfg).edit(task, progress="先に編集された作業")
    home._refocus(SimpleNamespace(widget=home.root))
    assert home.busy
    control = {
        "finish": home.complete_button, "attach": getattr(home, "version_button", None),
        "pause": home.resume_button, "conflict": home.resume_button,
    }[action]
    control.invoke()
    control.invoke()
    settle(home)
    (latest,) = Board(home.board.cfg).tasks()
    if action == "conflict":
        assert latest == updated and home.pause_entry.get() == "次の手順"
        assert "保存" in home.status["text"] and "更新" in home.status["text"]
    else:
        assert latest.revision == task.revision + 1
        assert latest.event == {"finish": "complete", "attach": "attach", "pause": "pause"}[action]
        if action == "pause":
            assert latest.next_step == "次の手順"
        else:
            assert confirmations == [True]
        assert home.selected == latest and home.view.state(latest) == "current"


def test_date_picker_keeps_unsubmitted_drafts_separate(desktop, tmp_path):
    home = desktop[0].workspace
    cfg = Config(vault_dir=tmp_path)
    then = Board(cfg).now() - timedelta(days=1)
    old = Board(cfg, now=lambda: then)
    old.review(old.create("週報"), None, "confirmed", result="前日の結果", share=True)
    home.start(cfg)
    settle(home)
    home.draft_buttons["daily"].invoke()
    settle(home)
    draft = home.drafts
    draft.text.insert("end", "今日の補足")
    draft.day_picker.current(1)
    draft._change_day()
    assert draft.day == then.date() and "前日の結果" in draft.value() and "今日の補足" not in draft.value()
    draft.text.insert("end", "昨日の補足")
    draft.tabs["request"].invoke()
    draft.tabs["daily"].invoke()
    assert "昨日の補足" in draft.value()
    draft.day_picker.current(0)
    draft._change_day()
    assert "昨日" not in draft.value() and "今日の補足" in draft.value()
    assert not cfg.daily_notes_path.exists()
    draft.win.destroy()


@pytest.mark.parametrize("fail", [True, False])
def test_submitted_form_cannot_discard_changes_while_blocked(desktop, tmp_path, monkeypatch, fail):
    home, task, _ = file_task(desktop, tmp_path)
    started, release = Event(), Event()
    submit = home.board.review

    def blocked(*args, **kwargs):
        started.set()
        assert release.wait(10)
        if fail:
            raise PermissionError()
        return submit(*args, **kwargs)

    monkeypatch.setattr(home.board, "review", blocked)
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **kw: None)
    home.correction_buttons[task.checks[0].id].invoke()
    editor = home.editor
    editor.share_box.invoke()
    editor.result.delete(0, "end")
    editor.result.insert(0, "本人が許可した文")
    editor.save_button.invoke()
    try:
        assert started.wait(5)
        assert str(editor.share_box["state"]) == "disabled"
        assert str(editor.radios["confirmed"]["state"]) == "disabled"
        assert str(editor.save_button["state"]) == "disabled"
        editor.share_box.invoke()
        editor.result.insert("end", "追加")
        assert editor.share.get() and editor.result.get() == "本人が許可した文"
    finally:
        release.set()
        settle(home)
    if fail:
        assert home.selected == task
        assert editor.share.get() and str(editor.share_box["state"]) == "normal"
        assert editor.result.get() == "本人が許可した文"
        assert str(editor.save_button["state"]) == "normal"
        editor.win.destroy()
    else:
        assert not editor.win.winfo_exists()
        assert home.selected.checks[0].share


@pytest.mark.parametrize("changed", [False, True])
def test_focus_return_during_confirmation_writes_once(desktop, tmp_path, monkeypatch, changed):
    home, before, _ = file_task(desktop, tmp_path, changed=changed)
    confirmations = []

    def confirm(*args, **kwargs):
        confirmations.append(args[0] if args else kwargs["title"])
        # Windows processes FocusIn in the nested native message loop, before
        # askyesno returns. A second event or a fast second click must not win.
        home._refocus(SimpleNamespace(widget=home.root))
        home._refocus(SimpleNamespace(widget=home.root))
        return True

    monkeypatch.setattr("tkinter.messagebox.askyesno", confirm)
    target = home.version_button if changed else home.complete_button
    target.invoke()
    target.invoke()
    settle(home)
    (saved,) = Board(home.board.cfg).tasks()
    assert saved.revision == before.revision + 1
    assert len(confirmations) == 1
    assert saved == home.selected and home.board.inspect(saved) == "current"
    assert saved.event == ("attach" if changed else "complete")
    assert saved.status == ("paused" if changed else "done")
    assert saved.checks[0].state == ("pending" if changed else "confirmed")
    assert "処理中" not in home.status["text"]


@pytest.mark.parametrize("changed", [False, True])
def test_cancel_still_reloads_without_saving(desktop, tmp_path, monkeypatch, changed):
    home, before, path = file_task(desktop, tmp_path, changed=changed)

    def cancel(*args, **kwargs):
        path.rename(tmp_path / "移動.csv")
        home._refocus(SimpleNamespace(widget=home.root))
        return False

    monkeypatch.setattr("tkinter.messagebox.askyesno", cancel)
    (home.version_button if changed else home.complete_button).invoke()
    settle(home)
    assert home.board.tasks() == (before,)
    assert home.view.state(home.selected) == "missing"


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("reason", ["replaced", "moved", "deleted", "unreadable", "concurrent"])
def test_dialog_conflict_does_not_approve_a_different_file_or_revision(
    desktop, tmp_path, monkeypatch, changed, reason
):
    home, before, path = file_task(desktop, tmp_path, changed=changed)
    expected = before

    def confirm(*args, **kwargs):
        nonlocal expected
        if reason == "replaced":
            path.write_bytes(b"different version again")
        elif reason == "moved":
            path.rename(tmp_path / "移動先.csv")
        elif reason == "deleted":
            path.unlink()
        elif reason == "unreadable":
            def denied(_):
                raise PermissionError()
            monkeypatch.setattr(work_files, "fingerprint", denied)
        else:
            expected = Board(home.board.cfg).edit(before, progress="別の画面で更新")
        return True

    monkeypatch.setattr("tkinter.messagebox.askyesno", confirm)
    (home.version_button if changed else home.complete_button).invoke()
    settle(home)
    assert home.board.tasks() == (expected,)
    home._refocus(SimpleNamespace(widget=home.root))
    settle(home)
    assert "保存できませんでした" in home.status["text"]
    assert any(text in home.status["text"] for text in ("再読み込み", "指定", "権限"))
    assert home.board.tasks() == (expected,)


@pytest.mark.parametrize("mode", ["complete", "attach", "judge"])
def test_file_changes_while_waiting_for_writer_lock(desktop, tmp_path, monkeypatch, mode):
    home, task, path = file_task(desktop, tmp_path, changed=mode == "attach")
    read_rows = Board._current_rows

    def changed_during_write(db):
        rows = read_rows(db)
        path.write_bytes(b"a different document")
        return rows

    monkeypatch.setattr(home.board, "_current_rows", changed_during_write)
    with pytest.raises(ValueError, match="変更"):
        if mode == "complete":
            home.board.complete(task)
        elif mode == "attach":
            home.board.attach(task, path)
        else:
            home.board.review(task, task.checks[0].id, "investigate")
    assert Board(home.board.cfg).tasks() == (task,)


def test_close_protects_edits_hidden_on_other_days_and_tabs(desktop, tmp_path, monkeypatch):
    home = desktop[0].workspace
    cfg = Config(vault_dir=tmp_path)
    then = Board(cfg).now() - timedelta(days=1)
    old = Board(cfg, now=lambda: then)
    old.review(old.create("前日の見積"), None, "confirmed")
    home.start(cfg)
    settle(home)
    home.draft_buttons["daily"].invoke()
    settle(home)
    draft = home.drafts
    approvals = []

    def answer(*args, **kwargs):
        approvals.append(kwargs.get("message") or args[1])
        return len(approvals) == 2

    monkeypatch.setattr("kaizenlog.work_forms.messagebox.askyesno", answer)
    draft.text.insert("end", "反映していない追記")
    draft.day_picker.current(1)
    draft._change_day()
    draft.tabs["request"].invoke()
    draft.close_button.invoke()
    assert len(approvals) == 1 and draft.win.winfo_exists() and not cfg.daily_notes_path.exists()
    assert "反映していない追記" not in approvals[0]
    draft.tabs["daily"].invoke()
    draft.day_picker.current(0)
    draft._change_day()
    assert "反映していない追記" in draft.value()
    draft.close_button.invoke()
    assert not draft.win.winfo_exists() and not cfg.daily_notes_path.exists()
    home.draft_buttons["daily"].invoke()
    settle(home)
    home.drafts.close_button.invoke()
    assert not home.drafts.win.winfo_exists() and len(approvals) == 2


def test_saving_journal_marks_only_that_day_as_saved(desktop, tmp_path, monkeypatch):
    home = desktop[0].workspace
    cfg = Config(vault_dir=tmp_path)
    home.start(cfg)
    settle(home)
    task = home.board.create("連絡")
    home.board.review(task, None, "confirmed")
    home.refresh()
    settle(home)
    home.draft_buttons["daily"].invoke()
    settle(home)
    draft = home.drafts
    actions = []
    monkeypatch.setattr(
        "kaizenlog.work_forms.messagebox.askyesno",
        lambda title, *args, **kwargs: actions.append(title) or True,
    )
    draft.text.insert("end", "\n明日折り返す")
    draft.note_button.invoke()
    settle(home)
    draft.tabs["request"].invoke()
    draft.close_button.invoke()
    assert not draft.win.winfo_exists() and actions == ["日誌に反映"]
    assert "明日折り返す" in next(cfg.daily_notes_path.rglob("*.md")).read_text(encoding="utf-8")


def test_resume_uses_same_priority_in_list_and_detail_and_finds_steps(desktop, tmp_path):
    home = desktop[0].workspace
    board = Board(Config(vault_dir=tmp_path))
    task = board.create("見積の確認", ai_report="金額を修正しました")
    task = board.add_check(task, "取引先名が正しいか")
    task = board.review(task, task.checks[0].id, "investigate", follow_up="送付先に電話をかける")
    task = board.add_check(task, "送料の扱い")
    home.start(board.cfg)
    settle(home)

    def left_labels():
        face = home.list.body.winfo_children()[0].winfo_children()[0]
        return [child["text"] for child in face.winfo_children() if child.winfo_class() == "Label"]

    assert task.checks[1].label in left_labels()
    home.filter_buttons["investigate"].invoke()
    settle(home)
    home.resume_button.invoke()
    settle(home)
    assert task.checks[0].label in left_labels()
    assert home._remaining(home.selected.checks).id == task.checks[0].id
    assert "Alt" in home.hint["text"]
    for fragment in ("電話", "金額を修正"):
        home.find_entry.delete(0, "end")
        home.find_entry.insert(0, fragment)
        home.find_work()
        settle(home)
        assert home.selected and home.selected.id == task.id


@pytest.mark.parametrize("manual_first", [True, False])
def test_suggested_questions_do_not_duplicate_manual_entries(tmp_path, manual_first):
    board = Board(Config(vault_dir=tmp_path))
    job = board.create("確認する")
    full = "ＣＳＶの文字化けがないか？"
    short = "csvの文字化けがないか"
    if manual_first:
        first = board.add_check(job, full)
        with pytest.raises(ValueError):
            board.add_checks(first, [short])
    else:
        first = board.add_checks(job, [short])
        with pytest.raises(ValueError):
            board.add_check(first, full)
    assert board.tasks() == (first,)
    assert len(first.checks) == 1


def test_resume_shortcut_never_pauses_or_reopens_and_respects_dialog(desktop, tmp_path):
    home = desktop[0].workspace
    home.start(Config(vault_dir=tmp_path))
    settle(home)
    memo = home.board.create("見積")
    home.refresh(memo.id)
    settle(home)
    home._resume_shortcut()
    settle(home)
    active = home.selected
    assert active.id == memo.id and active.status == "active"
    home._resume_shortcut()
    settle(home)
    assert home.board.tasks() == (active,)
    home.resume_button.invoke()
    settle(home)
    paused = home.selected
    home.memo_check_button.invoke()
    home._resume_shortcut()
    assert not home.busy and home.board.tasks() == (paused,)
    home.editor.win.destroy()
    done = home.board.complete(paused)
    home.done_tab.invoke()
    settle(home)
    home._resume_shortcut()
    settle(home)
    assert home.board.tasks() == (done,)
