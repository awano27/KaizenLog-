"""Explicitly selected local check examples and scoped personal suggestions."""

import sqlite3
from dataclasses import replace

import pytest

from kaizenlog.config import Config, PrivacyConfig
from kaizenlog.workspace import Board, Check, Conflict
from tests import test_workspace_home

desktop = test_workspace_home.desktop
settle = test_workspace_home.settle


@pytest.fixture
def source(tmp_path):
    board = Board(Config(vault_dir=tmp_path))
    task = board.create("CSVの点検", project="販売管理", ai_report="直しました")
    task = board.add_check(task, "会員番号の先頭ゼロが残るか")
    task = board.review(
        task,
        task.checks[0].id,
        "investigate",
        observed="元の値00127が127に変化",
        result="先頭ゼロが消える",
        follow_up="原本を照合",
        request="原因を確認",
        share=True,
    )
    return board, task


def register(board, task, scope="project", label=None):
    from kaizenlog.work_suggestions import remember

    check = task.checks[0]
    return remember(board, task, check.id, scope, check.label if label is None else label)


def test_old_store_is_read_only_until_a_question_is_explicitly_remembered(source):
    from kaizenlog.work_suggestions import choices, suggestion_count

    board, task = source
    before = board.path.read_bytes()
    assert suggestion_count(board, task) == 0 and not choices(board, task)
    assert board.path.read_bytes() == before
    with pytest.raises(ValueError):
        register(board, task, label="00127")
    assert before == board.path.read_bytes()
    register(board, task)
    assert board.tasks() == (task,)
    assert not choices(board, task)
    with board._connection() as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        rows = db.execute("SELECT * FROM work_suggestions").fetchall()
    assert len(rows) == 1 and task.checks[0].label in str(rows)
    assert all(
        raw not in str(rows)
        for raw in (
            "00127",
            "127に変化",
            "先頭ゼロが消える",
            "直しました",
            "CSVの点検",
            "原因を確認",
            "原本を照合",
        )
    )
    with pytest.raises(ValueError, match="登録"):
        register(board, task)
    assert Board(board.cfg).history(task.id)[0] == task


def test_scope_and_privacy_are_checked_before_use(source):
    from kaizenlog.work_suggestions import add_suggestions, choices, suggestion_count

    board, task = source
    register(board, task)
    register(board, task, "CSV・Excel", "出力後も桁数が合うか")
    same = board.create("次の確認", project=task.project)
    outside = board.create("別案件", project="他部署")
    none = board.create("案件名なし")
    assert suggestion_count(board, same) == 1
    assert all(suggestion_count(board, t) == 0 for t in (outside, none))
    assert not choices(board, outside) and not choices(board, none)
    assert not choices(board, outside, "見積書")
    (typed,) = choices(board, outside, "CSV・Excel")
    assert typed.label == "出力後も桁数が合うか"
    (item,) = choices(board, same)
    with pytest.raises(Conflict):
        add_suggestions(board, outside, (item,))
    with pytest.raises(Conflict):
        add_suggestions(board, same, (replace(item, label="偽の質問"),))
    new = add_suggestions(board, same, (item,))
    assert new.revision == same.revision + 1
    (question,) = new.checks
    assert question.id != task.checks[0].id
    assert question == Check(question.id, task.checks[0].label)
    assert not choices(board, new) and suggestion_count(board, new) == 0
    assert board.tasks()[0] == new
    assert not board.cfg.daily_notes_path.exists()


def test_skip_pause_manage_and_remove_have_different_scopes(source):
    from kaizenlog.work_suggestions import add_suggestions, choices, manage

    board, task = source
    register(board, task)
    first = board.create("次の仕事", project=task.project)
    second = board.create("三つ目", project=task.project)
    (initial,) = choices(board, first)
    manage(board, first, initial, "skip")
    assert not choices(Board(board.cfg), first)
    assert len(choices(board, second)) == 1
    with pytest.raises(Conflict):
        add_suggestions(board, first, (initial,))
    (hidden,) = choices(board, first, manage=True)
    assert hidden.skipped and not hidden.paused
    manage(board, first, hidden, "unskip")
    (restored,) = choices(board, first)
    manage(board, first, restored, "pause")
    assert not choices(board, first) and not choices(board, second)
    with pytest.raises(Conflict):
        manage(board, first, restored, "remove")
    (paused,) = choices(board, second, manage=True)
    assert paused.paused
    manage(board, second, paused, "resume")
    (active,) = choices(board, first)
    manage(board, first, active, "remove")
    assert not choices(Board(board.cfg), second, manage=True)
    assert board.history(task.id)[0].checks[0] == task.checks[0]


@pytest.mark.parametrize(
    "private",
    [
        "",
        " ",
        "a\nb",
        "a" * 241,
        "架空00127の値",
        "氏名@example.test",
        "売上.xlsx の確認",
        r"c:\work\data.csv",
        "佐藤様の手続",
        "販売管理専用の資料",
        "部署限定語",
        "携帯０９０１２３４５６７８",
        "株式会社あいうえおに確認",
        "青空（株）への案内",
        "佐藤 太郎の住所",
        "顧客原本.xlsm にも反映したか",
        "先頭ゼロが消える",
        "受注．ｃｓｖを照合",
        "token=example",
        "請求先@example.invalid",
    ],
)
def test_no_private_or_invalid_prompt_is_persisted(source, private):
    board, task = source
    board = Board(replace(board.cfg, privacy=PrivacyConfig(redact_patterns=["部署限定語"])))
    before = board.path.read_bytes()
    with pytest.raises(ValueError):
        register(board, task, label=private)
    assert before == board.path.read_bytes()


def test_registration_and_acceptance_recheck_live_task_and_candidate_in_same_transaction(source):
    from kaizenlog.work_suggestions import add_suggestions, choices, manage, remember

    board, task = source
    other = board.create("次の作業", project=task.project)
    with pytest.raises(ValueError):
        remember(board, task, "other-check", "project", "紐づかない項目")
    with pytest.raises(ValueError):
        register(board, task, scope="別案件")
    old = register(board, task)
    with pytest.raises(Conflict):
        register(board, replace(task, project="他部署"))
    changed = board.edit(task, project="担当変更")
    with pytest.raises(Conflict):
        manage(board, task, old, "pause")
    assert not choices(board, changed)
    (picked,) = choices(board, other)
    manage(board, other, picked, "pause")
    with pytest.raises(Conflict):
        add_suggestions(board, other, (picked,))
    assert not board.history(other.id)[0].checks
    assert board.history(other.id)[0] == other


def test_both_templates_are_optional_atomic_and_duplicate_safe(source):
    from kaizenlog.work_suggestions import TEMPLATES, add_examples

    board, _ = source
    csv = TEMPLATES["CSV・Excel"]
    estimate = TEMPLATES["見積書"]
    for label in ("氏名", "先頭ゼロ", "日付", "件数"):
        assert any(label in s for s in csv)
    for label in ("単価", "数量", "値引き後の合計"):
        assert any(label in s for s in estimate)
    task = board.create("提出前の照合")
    with pytest.raises(ValueError):
        add_examples(board, task, ())
    with pytest.raises(ValueError):
        add_examples(board, task, (csv[0], "未定義の例"))
    assert board.history(task.id) == (task,)
    reviewed = add_examples(board, task, (csv[0], csv[1], csv[0]))
    assert (reviewed.revision, len(reviewed.checks)) == (task.revision + 1, 2)
    assert all(c == Check(c.id, c.label) for c in reviewed.checks)
    later = add_examples(board, reviewed, (csv[1], estimate[-1]))
    assert [c.label for c in later.checks] == [csv[0], csv[1], estimate[-1]]
    with board._connection() as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='work_suggestions'").fetchall()


def test_unassigned_work_can_only_store_a_type_scoped_question(source):
    from kaizenlog.work_suggestions import choices

    board, _ = source
    job = board.add_check(board.create("案件なし"), "単価が正しいか")
    with pytest.raises(ValueError, match="案件"):
        register(board, job)
    register(board, job, "見積書")
    other = board.create("次の仕事")
    assert not choices(board, other)
    assert [s.label for s in choices(board, other, "見積書")] == ["単価が正しいか"]


def test_failed_optional_initialization_rolls_back_and_retries_cleanly(source, monkeypatch):
    from kaizenlog import work_suggestions

    board, task = source
    before = board.path.read_bytes()
    actual = work_suggestions._ensure_schema

    def interrupted(db):
        actual(db)
        raise sqlite3.OperationalError("simulated interruption")

    monkeypatch.setattr(work_suggestions, "_ensure_schema", interrupted)
    with pytest.raises(sqlite3.OperationalError):
        register(board, task)
    assert board.path.read_bytes() == before and board.tasks() == (task,)
    monkeypatch.setattr(work_suggestions, "_ensure_schema", actual)
    register(board, task)
    register(board, task, label="有効期間は正しいか")
    assert len(work_suggestions.choices(board, task, manage=True)) == 2


def test_bad_optional_rows_never_stop_normal_work(source):
    from kaizenlog.work_suggestions import suggestion_count

    board, task = source
    register(board, task)
    other = board.create("作業", project=task.project)
    with board._connection(write=True) as db:
        db.execute("UPDATE work_suggestions SET label=?", (b"broken",))
    assert suggestion_count(board, other) == 0
    assert board.add_check(other, "確認したい点").checks[0].label == "確認したい点"


def test_private_rule_change_hides_existing_question_and_prevents_stale_acceptance(source):
    from kaizenlog.work_suggestions import add_suggestions, choices, manage

    board, task = source
    register(board, task)
    other = board.create("来月の報告", project=task.project)
    (old,) = choices(board, other)
    strict = Board(replace(board.cfg, privacy=PrivacyConfig(redact_patterns=["先頭ゼロ"])))
    assert not choices(strict, other)
    (hidden,) = choices(strict, other, manage=True)
    assert "先頭ゼロ" not in hidden.label
    for stale in (old, hidden):
        with pytest.raises(Conflict):
            add_suggestions(strict, other, (stale,))
    assert board.history(other.id) == (other,)
    manage(strict, other, hidden, "remove")
    assert not choices(board, other)


def test_generalized_question_and_duplicate_spelling(source):
    from kaizenlog.work_suggestions import choices

    board, task = source
    register(board, task, label="仕様と一致するか？")
    with pytest.raises(ValueError, match="登録済み"):
        register(board, task, label="仕様と一致するか。")
    job = board.add_check(board.create("作業", project=task.project), "仕様と一致するか")
    assert not choices(board, job)


def open_picker(home):
    home.suggestions_button.invoke()
    settle(home)
    return home.suggestions


def select(combo, index):
    combo.current(index)
    combo.event_generate("<<ComboboxSelected>>")


def test_ui_examples_editable_registration_and_selected_only(desktop, source):
    from kaizenlog.work_suggestions import TEMPLATES, choices

    board, task = source
    home = desktop[0].workspace
    home.start(board.cfg)
    settle(home)
    ui = open_picker(home)
    question = TEMPLATES["見積書"][1]
    assert ui.example_boxes[task.checks[0].label]["state"] == "disabled"
    assert ui.apply["state"] == "disabled"
    ui.example_boxes[question].invoke()
    ui.apply.invoke()
    settle(home)
    assert len(home.selected.checks) == 2
    assert home.selected.checks[-1].label == question
    assert home.selected.checks[0] == task.checks[0]

    ui = open_picker(home)
    ui.tabs["remember"].invoke()
    assert not ui.question.get()
    select(ui.source_picker, 0)
    assert ui.question.get() == task.checks[0].label
    ui.question.delete(0, "end")
    ui.question.insert(0, "前後で桁数が合うか")
    ui.apply.invoke()
    settle(home)
    assert [s.label for s in choices(board, home.selected, manage=True)] == ["前後で桁数が合うか"]
    assert len(home.selected.checks) == 2


def test_ui_skip_resume_cancel_removal_then_accept(desktop, source, monkeypatch):
    from kaizenlog.work_suggestions import choices

    board, origin = source
    question = register(board, origin).label
    task = board.create("次の作業", project=origin.project)
    home = desktop[0].workspace
    home.start(board.cfg)
    settle(home)
    assert home.suggestion_count == 1
    ui = open_picker(home)
    ui.buttons[question, "skip"].invoke()
    settle(home)
    assert not choices(board, task)
    ui.tabs["manage"].invoke()
    ui.buttons[question, "unskip"].invoke()
    settle(home)
    ui.buttons[question, "pause"].invoke()
    settle(home)
    assert not choices(board, task)
    ui.buttons[question, "resume"].invoke()
    settle(home)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *args, **kwargs: False)
    ui.buttons[question, "remove"].invoke()
    settle(home)
    assert len(choices(board, task)) == 1
    ui.tabs["past"].invoke()
    ui.buttons[question, "add"].invoke()
    settle(home)
    assert home.suggestion_count == 0
    assert home.selected.id == task.id
    (check,) = home.selected.checks
    assert check == Check(check.id, question)


def test_ui_no_automatic_type_or_private_prefill(desktop, source):
    from kaizenlog.work_suggestions import choices

    board, origin = source
    register(board, origin, "見積書", "合計が合うか")
    task = board.add_check(board.create("見積書"), "佐藤様の00127.xlsxに問題があるか")
    home = desktop[0].workspace
    home.start(board.cfg)
    settle(home)
    ui = open_picker(home)
    ui.tabs["past"].invoke()
    assert not ui.buttons
    select(ui.scope_picker, 1)
    settle(home)
    assert ("合計が合うか", "add") in ui.buttons
    ui.tabs["remember"].invoke()
    select(ui.source_picker, 0)
    assert not ui.question.get()
    ui.question.insert(0, "数量が正しいか")
    ui.apply.invoke()
    settle(home)
    assert [s.label for s in choices(board, task, "見積書", manage=True)] == [
        "数量が正しいか",
        "合計が合うか",
    ]
    assert not choices(board, task, manage=True)


def test_ui_stale_question_does_not_save_or_lose_the_draft(desktop, source, monkeypatch):
    from kaizenlog.work_suggestions import choices

    board, task = source
    home = desktop[0].workspace
    home.start(board.cfg)
    settle(home)
    ui = open_picker(home)
    ui.tabs["remember"].invoke()
    select(ui.source_picker, 0)
    ui.question.delete(0, "end")
    ui.question.insert(0, "列の順番が正しいか")
    other = board.edit(task, project="別の案件")
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, why, **kw: errors.append(why))
    ui.apply.invoke()
    settle(home)
    assert errors and "再読み込み" in errors[0]
    assert ui.question.get() == "列の順番が正しいか"
    assert str(ui.source_picker["state"]) == "readonly"
    assert ui.apply["state"] == "normal"
    assert not choices(board, other, manage=True)
    ui.close_button.invoke()


def test_ui_accept_several_candidates_at_once_without_losing_or_partially_saving(
    desktop, source, monkeypatch
):
    from kaizenlog.work_suggestions import choices, manage

    board, origin = source
    names = ("先頭ゼロが残るか", "小数点が残るか", "引用符を含む列は正しいか")
    for name in names:
        register(board, origin, label=name)
    task = board.create("次の作業", project=origin.project)
    home = desktop[0].workspace
    home.start(board.cfg)
    settle(home)
    ui = open_picker(home)
    for name in names[:2]:
        ui.past_boxes[name].invoke()
    assert "2件" in ui.apply["text"]
    assert ui.buttons[names[0], "add"]["state"] == "disabled"
    ui.buttons[names[-1], "skip"].invoke()
    settle(home)
    assert "2件" in ui.apply["text"]
    errors = []
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda title, why, **kw: errors.append(why))
    newer = next(s for s in choices(board, task) if s.label == names[0])
    manage(board, task, newer, "pause")
    ui.apply.invoke()
    settle(home)
    assert errors and "候補" in errors[0]
    assert board.history(task.id) == (task,)
    assert "2件" in ui.apply["text"]
    ui.close_button.invoke()
    settle(home)
    paused = next(s for s in choices(board, task, manage=True) if s.paused)
    manage(board, task, paused, "resume")
    ui = open_picker(home)
    for name in names[:2]:
        ui.past_boxes[name].invoke()
    ui.apply.invoke()
    settle(home)
    assert {c.label for c in home.selected.checks} == set(names[:2])
    assert home.selected.revision == task.revision + 1
    assert all(c == Check(c.id, c.label) for c in home.selected.checks)
