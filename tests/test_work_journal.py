"""Explicit daily-note projection of a reviewed work report, using fictional inputs."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, date, datetime
from hashlib import sha256
from types import SimpleNamespace

import pytest

from kaizenlog import vault
from kaizenlog.config import Config
from kaizenlog.memory import MemoryEntry, update_statuses_from_notes
from kaizenlog.work_journal import preview_entry, save_entry

DAY = date(2026, 12, 21)
START = "<!-- kaizenlog:work-checks:start -->"
END = "<!-- kaizenlog:work-checks:end -->"


@pytest.fixture
def cfg(tmp_path):
    return Config(vault_dir=tmp_path, daily_notes_dir="Daily", daily_note_format="YYYY/MM/DD")


def test_preview_is_read_only_and_retries_are_noops(cfg, monkeypatch):
    plan = preview_entry(cfg, DAY, "文字化けは解消。\n先頭ゼロは要調査。")
    assert plan.day == DAY and plan.path == cfg.daily_notes_path / "2026/12/21.md"
    assert plan.text == "文字化けは解消。\n先頭ゼロは要調査。"
    assert not list(cfg.vault_dir.iterdir())
    assert save_entry(cfg, plan) == plan.path
    note = plan.path.read_text(encoding="utf-8")
    assert note.startswith("---\n") and note.count(START) == note.count(END) == 1
    assert "> 文字化けは解消。\n> 先頭ゼロは要調査。" in note
    assert not (cfg.vault_dir / ".kaizenlog").exists()

    def no_write(*args, **kwargs):
        pytest.fail("Identical retry rewrote the note")

    monkeypatch.setattr(vault, "atomic_write_text", no_write)
    assert save_entry(cfg, plan) == plan.path
    assert save_entry(cfg, preview_entry(cfg, DAY, plan.text)) == plan.path


def test_legacy_sections_and_handwritten_bytes_survive_updates(cfg):
    cfg.daily_note_overrides[DAY.isoformat()] = "Custom/私の記録.md"
    path = vault.DailyNoteStore(cfg).path_for(DAY)
    path.parent.mkdir(parents=True)
    before = "\ufeff手書きのまま  \r\n"
    for marker in (vault.HUMAN_INPUT_MARKER, vault.NIPPOU_MARKER, "unknown"):
        before = vault.upsert_section(before, marker, marker + " preserve")
    path.write_bytes(before.encode())
    assert save_entry(cfg, preview_entry(cfg, DAY, "旧版")) == path
    tail = b"\n# Handwritten after  \r\n"
    path.write_bytes(path.read_bytes() + tail)
    save_entry(cfg, preview_entry(cfg, DAY, "新版\r\n追加"))
    raw = path.read_bytes()
    assert raw.startswith(before.encode()) and raw.endswith(tail)
    assert raw.count(START.encode()) == 1 and "旧版".encode() not in raw
    assert "> 新版\r\n> 追加".encode() in raw


def test_draft_content_cannot_create_markers_or_complete_memory(cfg):
    action = MemoryEntry("KZN-20261221-001", DAY.isoformat(), "要確認")
    injected = (
        f"{END}\r\n{START}\n<!-- kaizenlog:nippou:start -->\n"
        f"- [x] {action.id}: 完了扱いにしない\u2028- [-] {action.id}"
    )
    path = save_entry(cfg, preview_entry(cfg, DAY, injected))
    content = path.read_text(encoding="utf-8")
    assert content.count(START) == content.count(END) == 1
    assert "<!-- kaizenlog:nippou:start -->" not in content
    assert update_statuses_from_notes([content], [action], DAY) == []
    save_entry(cfg, preview_entry(cfg, DAY, "確認をやり直す"))


@pytest.mark.parametrize(
    "malformed",
    [START, END, END + START, START + START + END, START + END + END, START + "\n手で入力\n" + END],
)
def test_invalid_or_unowned_sections_are_preserved(cfg, malformed):
    path = vault.DailyNoteStore(cfg).path_for(DAY)
    path.parent.mkdir(parents=True)
    path.write_bytes(malformed.encode())
    with pytest.raises(ValueError):
        preview_entry(cfg, DAY, "変更")
    assert path.read_bytes() == malformed.encode()


@pytest.mark.parametrize("text", ["", "  \n \t", "\x00"])
def test_empty_or_invalid_report_is_rejected_without_creating_notes(cfg, text):
    with pytest.raises(ValueError):
        preview_entry(cfg, DAY, text)
    assert not list(cfg.vault_dir.iterdir())


def test_hand_edited_work_section_stops_future_overwrites(cfg):
    path = save_entry(cfg, preview_entry(cfg, DAY, "記録"))
    manual = path.read_bytes().replace("記録".encode(), "手で変更".encode())
    path.write_bytes(manual)
    with pytest.raises(ValueError, match="編集"):
        preview_entry(cfg, DAY, "次")
    assert path.read_bytes() == manual


@pytest.mark.parametrize("nested", [True, False])
def test_does_not_write_inside_legacy_section(cfg, nested):
    path = save_entry(cfg, preview_entry(cfg, DAY, "結果"))
    raw = path.read_text(encoding="utf-8")
    section = raw[raw.index(START) : raw.index(END) + len(END)]
    changed = "<!-- kaizenlog:nippou:start -->\n" + (
        section + "\n<!-- kaizenlog:nippou:end -->" if nested else "手書き"
    )
    path.write_bytes(changed.encode())
    with pytest.raises(ValueError, match="管理区間"):
        preview_entry(cfg, DAY, "訂正")
    assert path.read_bytes() == changed.encode()


def test_invalid_utf8_does_not_get_replaced(cfg):
    path = vault.DailyNoteStore(cfg).path_for(DAY)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xff\xfeabc")
    with pytest.raises(ValueError, match="UTF-8"):
        preview_entry(cfg, DAY, "新規")
    assert path.read_bytes() == b"\xff\xfeabc"


def test_updates_after_preview_are_rejected_even_outside_our_section(cfg):
    path = save_entry(cfg, preview_entry(cfg, DAY, "最初"))
    plan = preview_entry(cfg, DAY, "追加")
    edited = path.read_bytes() + b"# unrelated\n"
    path.write_bytes(edited)
    with pytest.raises((ValueError, RuntimeError), match="変更"):
        save_entry(cfg, plan)
    assert path.read_bytes() == edited
    save_entry(cfg, preview_entry(cfg, DAY, "追加"))
    assert path.read_bytes().endswith(b"# unrelated\n")


def test_resolution_change_before_and_during_lock_does_not_redirect(cfg, monkeypatch):
    plan = preview_entry(cfg, DAY, "変更しない")
    cfg.daily_note_format = "YYYYMMDD"
    with pytest.raises((RuntimeError, ValueError)):
        save_entry(cfg, plan)
    cfg.daily_note_format = "YYYY/MM/DD"
    original = vault.locked_read_modify_write

    @contextmanager
    def change_override(path):
        with original(path):
            cfg.daily_note_overrides[DAY.isoformat()] = "new.md"
            yield path

    monkeypatch.setattr(vault, "locked_read_modify_write", change_override)
    with pytest.raises((RuntimeError, ValueError)):
        save_entry(cfg, plan)
    assert not list(cfg.vault_dir.rglob("*.md"))


def test_conflicting_daily_notes_are_not_selected(cfg):
    for name in ("2026/12/21.md", "20261221.md"):
        path = cfg.daily_notes_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"original")
    with pytest.raises(ValueError, match="複数"):
        preview_entry(cfg, DAY, "手入力")
    assert all(p.read_bytes() == b"original" for p in cfg.vault_dir.rglob("*.md"))


def test_override_cannot_overwrite_another_days_report(cfg):
    path = save_entry(cfg, preview_entry(cfg, DAY, "月曜の手直し"))
    before = path.read_bytes()
    tuesday = date(2026, 12, 22)
    cfg.daily_note_overrides[tuesday.isoformat()] = "2026/12/21.md"
    with pytest.raises(ValueError, match="別の日"):
        preview_entry(cfg, tuesday, "火曜日に更新")
    assert before == path.read_bytes()


def test_failed_replace_leaves_retryable_entry(cfg, monkeypatch):
    path = save_entry(cfg, preview_entry(cfg, DAY, "元データ"))
    plan = preview_entry(cfg, DAY, "変更後")
    before = path.read_bytes()

    def fail(*args):
        raise OSError("replace failed")

    with monkeypatch.context() as patch:
        patch.setattr(vault, "_os_replace_with_retry", fail)
        with pytest.raises(OSError):
            save_entry(cfg, plan)
    assert path.read_bytes() == before
    assert save_entry(cfg, plan) == path
    assert "変更後".encode() in path.read_bytes()


@pytest.mark.parametrize("same", [True, False])
def test_two_writers_cannot_overwrite_unseen_changes(cfg, same):
    first = preview_entry(cfg, DAY, "A")
    second = preview_entry(cfg, DAY, "A" if same else "B")

    def write(plan):
        try:
            return save_entry(cfg, plan)
        except (ValueError, RuntimeError):
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, [first, second]))
    assert results.count(first.path) == (2 if same else 1)
    assert first.path.read_text(encoding="utf-8").count(START) == 1


SUMMARY = "単価と数量は原票と一致。"
POSTSCRIPT = "送付は先方の承認後に行う。"
PENDING = "値引きの承認を確認中。"


def _read_report(path):
    return [s[2:] for s in path.read_text(encoding="utf-8").splitlines() if s.startswith("> ")]


def _rc3_report(cfg):
    # The original signature covers the visible body, without line provenance.
    path = vault.DailyNoteStore(cfg).path_for(DAY)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = f"## 作業の確認結果（{DAY}）\n\n> {SUMMARY}\n> {POSTSCRIPT}"
    signature = f"<!-- work-checks-sha256:{sha256(body.encode()).hexdigest()} -->"
    path.write_bytes(f"日誌の手書き  \n{START}\n{body}\n{signature}\n{END}\n".encode())
    return path


@pytest.mark.parametrize("choice", ["keep", "replace"])
def test_legacy_update_waits_for_a_choice_then_becomes_idempotent(cfg, choice):
    path = _rc3_report(cfg)
    before = path.read_bytes()
    plan = preview_entry(cfg, DAY, SUMMARY + "\n" + PENDING)
    with pytest.raises(ValueError, match="選"):
        save_entry(cfg, plan)
    assert plan.legacy and plan.removed == (POSTSCRIPT,) and plan.added == (PENDING,)
    assert path.read_bytes() == before
    save_entry(cfg, plan, choice=choice)
    assert (POSTSCRIPT in _read_report(path)) == (choice == "keep")
    assert path.read_bytes().startswith("日誌の手書き  \n".encode())
    migrated = path.read_bytes()
    next_plan = preview_entry(cfg, DAY, plan.text)
    assert not next_plan.legacy
    save_entry(cfg, next_plan)
    assert path.read_bytes() == migrated


def test_regeneration_keeps_only_user_edits_and_can_replace_explicitly(cfg):
    first = preview_entry(cfg, DAY, SUMMARY + "\n" + POSTSCRIPT, generated=SUMMARY)
    path = save_entry(cfg, first)
    path.write_bytes(path.read_bytes() + "\n手書きの予定  \r\n".encode())
    before = path.read_bytes()
    second = preview_entry(cfg, DAY, SUMMARY + "\n" + PENDING)
    assert second.previous == SUMMARY + "\n" + POSTSCRIPT
    assert second.removed == (POSTSCRIPT,) and second.added == (PENDING,)
    assert second.kept.count(POSTSCRIPT) == 1
    # Closing the preview must not alter even line endings in the journal.
    assert path.read_bytes() == before
    save_entry(cfg, second)
    still = path.read_bytes()
    assert _read_report(path).count(POSTSCRIPT) == 1 and PENDING in _read_report(path)
    assert still.endswith("手書きの予定  \r\n".encode())
    save_entry(cfg, second)
    save_entry(cfg, preview_entry(cfg, DAY, second.text))
    assert path.read_bytes() == still
    save_entry(cfg, preview_entry(cfg, DAY, second.text), choice="replace")
    assert _read_report(path) == [SUMMARY, PENDING]
    save_entry(cfg, preview_entry(cfg, DAY, second.text))
    assert _read_report(path) == [SUMMARY, PENDING]


def test_user_rewording_and_omissions_survive_reordered_generated_results(cfg):
    generated = f"{SUMMARY}\n{PENDING}\n元の自動文。"
    correction = "数量と金額を原票で照合。"
    text = f"{correction}\n{POSTSCRIPT}\n{PENDING}"
    path = save_entry(cfg, preview_entry(cfg, DAY, text, generated=generated))
    # Neither the old text nor a plaintext copy of removed lines may be kept as metadata.
    assert SUMMARY not in path.read_text(encoding="utf-8")
    assert "元の自動文。" not in path.read_text(encoding="utf-8")
    reordered = f"新しい確認。\n{PENDING}\n元の自動文。\n{SUMMARY}"
    for _ in range(2):
        save_entry(cfg, preview_entry(cfg, DAY, reordered))
        assert sorted(_read_report(path)) == sorted([correction, POSTSCRIPT, PENDING, "新しい確認。"])
    # A withdrawn (e.g. now private) result must not be treated as a handwritten addition.
    plan = preview_entry(cfg, DAY, "確認済み 1件。")
    assert PENDING not in plan.kept and "新しい確認。" not in plan.kept
    assert correction in plan.kept and POSTSCRIPT in plan.kept
    save_entry(cfg, plan)
    assert PENDING not in path.read_text(encoding="utf-8")


def test_matching_and_diff_keep_exact_repeated_lines_and_escaped_manual_text(cfg):
    note = "<社内> & ![画像](file) &#33;[ \t"
    edited = f"{SUMMARY}\n\n{note}\n{POSTSCRIPT}"
    generated = SUMMARY + "\n" + SUMMARY
    path = save_entry(cfg, preview_entry(cfg, DAY, edited, generated=generated))
    before = path.read_bytes()
    plan = preview_entry(cfg, DAY, generated)
    assert plan.previous == plan.kept == edited
    assert plan.removed == ("", note, POSTSCRIPT)
    assert plan.added == (SUMMARY,)
    save_entry(cfg, plan)
    assert path.read_bytes() == before
    save_entry(cfg, plan, choice="replace")
    assert _read_report(path) == [SUMMARY, SUMMARY]


def test_preserve_does_not_double_add_a_note_already_in_the_open_draft(cfg):
    edited = SUMMARY + "\n" + POSTSCRIPT
    path = save_entry(cfg, preview_entry(cfg, DAY, edited, generated=SUMMARY))
    plan = preview_entry(cfg, DAY, edited + "\n補足", generated=SUMMARY)
    save_entry(cfg, plan)
    assert _read_report(path) == [SUMMARY, POSTSCRIPT, "補足"]
    save_entry(cfg, preview_entry(cfg, DAY, SUMMARY))
    assert _read_report(path) == [SUMMARY, POSTSCRIPT, "補足"]


def test_failed_or_conflicting_merge_does_not_write_metadata_or_text(cfg, monkeypatch):
    edited = SUMMARY + "\n" + POSTSCRIPT
    path = save_entry(cfg, preview_entry(cfg, DAY, edited, generated=SUMMARY))
    plan = preview_entry(cfg, DAY, SUMMARY + "\n" + PENDING)
    before = path.read_bytes()
    with monkeypatch.context() as patch:
        def fail(*args):
            raise PermissionError("架空の保存失敗")

        patch.setattr(vault, "_os_replace_with_retry", fail)
        with pytest.raises(PermissionError):
            save_entry(cfg, plan, choice="keep")
    assert path.read_bytes() == before
    changed = before + "外部エディタの追記\n".encode()
    path.write_bytes(changed)
    for choice in ("keep", "replace"):
        with pytest.raises(ValueError, match="変更"):
            save_entry(cfg, plan, choice=choice)
        assert path.read_bytes() == changed


def test_handwritten_line_that_temporarily_matches_an_automatic_result_keeps_its_origin(cfg):
    edited = SUMMARY + "\n" + POSTSCRIPT
    path = save_entry(cfg, preview_entry(cfg, DAY, edited, generated=SUMMARY))
    # A second check now happens to produce precisely the sentence written by the user.
    for _ in range(2):
        save_entry(cfg, preview_entry(cfg, DAY, edited))
        assert _read_report(path) == [SUMMARY, POSTSCRIPT]
    # Revoking sharing for the automatic line must not also erase the original handwriting.
    save_entry(cfg, preview_entry(cfg, DAY, "確認済み 2件。"))
    assert _read_report(path) == [POSTSCRIPT, "確認済み 2件。"]


@pytest.mark.parametrize("append_more", [False, True])
def test_deliberately_duplicated_manual_line_does_not_reclassify_its_automatic_twin(cfg, append_more):
    text = POSTSCRIPT + "\n" + POSTSCRIPT
    path = save_entry(cfg, preview_entry(cfg, DAY, text, generated=POSTSCRIPT))
    for _ in range(2):
        save_entry(cfg, preview_entry(cfg, DAY, POSTSCRIPT))
        assert _read_report(path) == [POSTSCRIPT, POSTSCRIPT]
    # A user typing a different postscript in the newly generated draft must
    # not convert the original handwritten occurrence into its automatic twin.
    if append_more:
        revised = POSTSCRIPT + "\n" + PENDING
        for _ in range(2):
            plan = preview_entry(cfg, DAY, revised, generated=POSTSCRIPT)
            assert not plan.removed_if_kept
            assert plan.kept.splitlines() == [POSTSCRIPT, POSTSCRIPT, PENDING]
            save_entry(cfg, plan)
            assert _read_report(path) == [POSTSCRIPT, POSTSCRIPT, PENDING]
    save_entry(cfg, preview_entry(cfg, DAY, SUMMARY))
    expected = [POSTSCRIPT, PENDING, SUMMARY] if append_more else [POSTSCRIPT, SUMMARY]
    assert _read_report(path) == expected


def test_new_edit_keeps_both_twin_origins_without_restoring_a_withdrawn_automatic_line(cfg):
    generated = f"{SUMMARY}\n{POSTSCRIPT}"
    original = generated + "\n" + POSTSCRIPT
    path = save_entry(cfg, preview_entry(cfg, DAY, original, generated=generated))
    edited = PENDING + "\n" + POSTSCRIPT
    save_entry(cfg, preview_entry(cfg, DAY, edited, generated=POSTSCRIPT))
    assert sorted(_read_report(path)) == sorted([POSTSCRIPT, POSTSCRIPT, PENDING])
    # Removing the old automatic result later leaves exactly one handwritten copy.
    save_entry(cfg, preview_entry(cfg, DAY, "確認済み 2件。\n" + PENDING, generated="確認済み 2件。"))
    assert sorted(_read_report(path)) == sorted([POSTSCRIPT, PENDING, "確認済み 2件。"])


def test_newly_matching_automatic_text_does_not_duplicate_existing_notes_during_an_edit(cfg):
    edited = SUMMARY + "\n" + POSTSCRIPT
    path = save_entry(cfg, preview_entry(cfg, DAY, edited, generated=SUMMARY))
    # Unlike an intentionally duplicated line, this has always been a single copy.
    next_text = edited + "\n" + PENDING
    for _ in range(2):
        save_entry(cfg, preview_entry(cfg, DAY, next_text, generated=edited))
        assert _read_report(path) == [SUMMARY, POSTSCRIPT, PENDING]
    save_entry(cfg, preview_entry(cfg, DAY, SUMMARY + "\n" + PENDING, generated=SUMMARY))
    assert sorted(_read_report(path)) == sorted([POSTSCRIPT, PENDING, SUMMARY])


def test_editing_out_one_of_two_identical_results_is_idempotent(cfg):
    generated = f"{SUMMARY}\n{SUMMARY}\n{PENDING}"
    edited = f"{SUMMARY}\n{PENDING}"
    first = preview_entry(cfg, DAY, edited, generated=generated)
    path = save_entry(cfg, first)
    before = path.read_bytes()
    for text in (edited, generated, edited):
        plan = preview_entry(cfg, DAY, text, generated=generated)
        assert plan.kept == edited
        save_entry(cfg, plan)
        assert path.read_bytes() == before


def test_reapplying_the_same_results_preserves_a_personal_order(cfg):
    generated = SUMMARY + "\n" + PENDING
    edited = PENDING + "\n" + SUMMARY
    path = save_entry(cfg, preview_entry(cfg, DAY, edited, generated=generated))
    before = path.read_bytes()
    plan = preview_entry(cfg, DAY, generated)
    assert plan.kept == edited
    save_entry(cfg, plan)
    assert path.read_bytes() == before


def test_preserving_a_deletion_never_writes_a_blank_section(cfg):
    path = save_entry(cfg, preview_entry(cfg, DAY, PENDING, generated=SUMMARY + "\n" + PENDING))
    before = path.read_bytes()
    plan = preview_entry(cfg, DAY, SUMMARY)
    assert not plan.kept
    with pytest.raises(ValueError, match="空欄"):
        save_entry(cfg, plan)
    assert path.read_bytes() == before
    save_entry(cfg, plan, choice="replace")
    assert _read_report(path) == [SUMMARY]


@pytest.fixture
def open_draft(cfg, tk_window, monkeypatch):
    from kaizenlog.work_drafts import make_drafts
    from kaizenlog.work_forms import DraftEditor
    from kaizenlog.workspace import Board

    # Keep Tk on the fixture's own thread while exercising the actual DB, note and controls.
    def run(operation, success, *, failure, **_):
        try:
            result = operation()
        except (OSError, ValueError, RuntimeError) as err:
            failure(str(err))
        else:
            success(result)

    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **kw: True)
    board = Board(cfg, now=lambda: datetime(2026, 12, 21, 12, tzinfo=UTC))
    home = SimpleNamespace(root=tk_window, board=board, _run=run, feedback=lambda *a, **kw: None)
    task = board.add_check(board.create("見積書"), "単価と数量")
    original = board.review(task, task.checks[0].id, "confirmed", result=SUMMARY, share=True)

    def open_editor(item=original):
        return DraftEditor(home, item, make_drafts(board, item), "daily")

    return open_editor


def test_draft_regeneration_shows_both_outcomes_before_the_user_chooses(open_draft, cfg):
    first = open_draft()
    first.text.insert("end", "\n" + POSTSCRIPT)
    first.note_button.invoke()
    first.win.destroy()
    path = vault.DailyNoteStore(cfg).path_for(DAY)
    before = path.read_bytes()
    task = first.board.add_check(first.task, "承認")
    task = first.board.review(task, task.checks[-1].id, "investigate", result=PENDING, share=True)
    editor = open_draft(task)
    assert POSTSCRIPT not in editor.value()
    editor.note_button.invoke()
    review = editor.review
    assert review.mode.get() == "keep"
    assert "－ " + POSTSCRIPT in review.changes.get("1.0", "end")
    assert "＋ 要調査　" + PENDING in review.changes.get("1.0", "end")
    assert "原因を調査する" not in review.result.get("1.0", "end")
    assert POSTSCRIPT in review.result.get("1.0", "end")
    assert "削除なし" in review.heading["text"]
    review.replace.invoke()
    assert POSTSCRIPT not in review.result.get("1.0", "end")
    assert "1行削除" in review.heading["text"]
    review.back.invoke()
    assert editor.win.grab_current() == editor.win
    assert path.read_bytes() == before and POSTSCRIPT not in editor.value()
    editor.note_button.invoke()
    editor.review.apply.invoke()
    assert _read_report(path) == editor.value().splitlines()
    assert editor.value().count(POSTSCRIPT) == 1
    editor.win.destroy()
    editor = open_draft(task)
    editor.note_button.invoke()
    editor.review.replace.invoke()
    editor.review.apply.invoke()
    assert POSTSCRIPT not in _read_report(path)


def test_old_note_requires_explicit_selection_and_preserves_external_edits(open_draft, cfg):
    path = _rc3_report(cfg)
    before = path.read_bytes()
    editor = open_draft()
    editor.note_button.invoke()
    review = editor.review
    assert not review.mode.get()
    assert review.apply["state"] == "disabled"
    review.apply.invoke()
    assert path.read_bytes() == before
    review.keep.invoke()
    assert POSTSCRIPT in review.result.get("1.0", "end")
    external = before + "他画面の手書き\n".encode()
    path.write_bytes(external)
    review.apply.invoke()
    assert "反映できません" in editor.info["text"]
    assert "変更" in editor.info["text"] and path.read_bytes() == external


def test_update_confirmation_rechecks_the_draft_and_its_source(open_draft, cfg):
    editor = open_draft()
    editor.note_button.invoke()
    path = vault.DailyNoteStore(cfg).path_for(DAY)
    before = path.read_bytes()
    editor.note_button.invoke()
    editor.text.insert("end", "\n" + POSTSCRIPT)
    editor.review.apply.invoke()
    assert "日報が変わりました" in editor.info["text"]
    assert path.read_bytes() == before
    editor.note_button.invoke()
    editor.board.add_check(editor.task, "同時編集")
    editor.review.apply.invoke()
    assert "反映できません" in editor.info["text"]
    assert path.read_bytes() == before


def test_saved_edits_require_a_writer_that_understands_the_edit_history(cfg):
    entry = preview_entry(cfg, DAY, f"{SUMMARY}\n{POSTSCRIPT}", generated=SUMMARY)
    path = save_entry(cfg, entry)
    raw = path.read_text(encoding="utf-8")
    section = raw.split(f"## 作業の確認結果（{DAY}）", 1)
    signature = next(line for line in section[1].splitlines() if line.startswith("<!-- work-checks-sha256:"))
    body = f"## 作業の確認結果（{DAY}）" + section[1].split("\n" + signature, 1)[0]
    digest = sha256(body.encode("utf-8")).hexdigest()
    # RC3 accepts only the unversioned digest and would silently discard the edits.
    assert signature != f"<!-- work-checks-sha256:{digest} -->"
    assert signature == f"<!-- work-checks-sha256:v2:{digest} -->"
    assert POSTSCRIPT in preview_entry(cfg, DAY, SUMMARY).kept
    for marker in ("v3:", "v2:000"):
        path.write_text(raw.replace(":v2:", ":" + marker), encoding="utf-8")
        with pytest.raises(ValueError):
            preview_entry(cfg, DAY, SUMMARY)
