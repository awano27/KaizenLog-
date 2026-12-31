"""Weekly and monthly review of the home's own records."""

import sqlite3
from datetime import date, datetime, timedelta, timezone
from time import monotonic, sleep

import pytest

from kaizenlog import work_review
from kaizenlog.config import Config
from kaizenlog.work_review import Period, read_review, render
from kaizenlog.workspace import Board
from tests import test_workspace_home

desktop = test_workspace_home.desktop
settle = test_workspace_home.settle


class Days:
    def __init__(self):
        self.day = 1

    def __call__(self):
        return datetime(2026, 12, self.day, 10, tzinfo=timezone(timedelta(hours=9)))


@pytest.fixture
def filled(tmp_path):
    clock = Days()
    board = Board(Config(vault_dir=tmp_path), clock)
    clock.day = 14
    invoice = board.add_check(board.create("見積の照合", project="A社", next_step="値引き"), "合計")
    call = board.create("電話の折り返し")
    clock.day = 16
    invoice = board.review(board.resume(invoice), invoice.checks[0].id, "confirmed")
    clock.day = 22
    board.complete(invoice)
    board.edit(call, title="電話の件")
    return board, clock


def _loaded(home, window, name=""):
    limit = monotonic() + 8
    while not (window.review and window.review.period == window.period and name in window.name["text"]):
        assert monotonic() < limit
        home.root.update()
        sleep(0.01)


def test_periods_cover_whole_weeks_and_months():
    week = Period.around("week", date(2027, 1, 1))
    assert (week.first, week.last) == (date(2026, 12, 28), date(2027, 1, 3))
    month = Period.around("month", date(2026, 12, 31))
    assert (month.first, month.last) == (date(2026, 12, 1), date(2026, 12, 31))
    assert month.moved(1) == Period("month", date(2027, 1, 1), date(2027, 1, 31))
    assert month.moved(-1).last == date(2026, 11, 30) and week.moved(-1).last == date(2026, 12, 27)
    assert Period.around("month", date(2028, 2, 10)).last == date(2028, 2, 29)


def test_past_week_keeps_its_own_state_and_an_edit_is_not_work(filled):
    board, _ = filled
    old = read_review(board, Period.around("week", date(2026, 12, 14)))
    assert [(e.task.title, e.task.status, e.days) for e in old.entries] == [
        ("電話の件", "paused", 1), ("見積の照合", "active", 2),
    ]
    assert (old.confirmed, old.issues) == (1, 0)
    new = read_review(board, Period.around("week", date(2026, 12, 22)))
    assert [(e.task.title, e.task.status) for e in new.entries] == [("見積の照合", "done")]
    assert new.confirmed == 0
    month = read_review(board, Period.around("month", date(2026, 12, 1)))
    assert month.summary == "動かした作業 2件　完了 1件　確認済み 1件　要調査 0件"
    assert render(old)[0].split("\n")[3:] == [
        "■ A社", "途中　見積の照合（2日）　次に　値引き", "", "■ 案件未指定", "途中　電話の件",
    ]


def test_deleted_job_leaves_the_review_and_an_empty_period_says_so(filled, tmp_path):
    board, _ = filled
    for task in board.tasks():
        board.delete(task)
    review = read_review(board, Period.around("month", date(2026, 12, 1)))
    assert not review.entries and "ありません" in render(review)[0]
    fresh = Board(Config(vault_dir=tmp_path / "new"))
    assert not read_review(fresh, review.period).entries and not (tmp_path / "new").exists()


def test_window_moves_between_periods_and_copies_without_private_words(desktop, filled, monkeypatch):
    board, clock = filled
    clock.day = 23
    board.create("注文 12345 の確認", project="A社")
    monkeypatch.setattr("kaizenlog.work_home.Board", lambda cfg: board)
    home = desktop[0].workspace
    home.start(board.cfg)
    settle(home)
    home.review_button.invoke()
    window = home.review
    assert window.copy_button["state"] == "disabled"
    window.copy()
    assert "コピー" not in window.info["text"]
    _loaded(home, window)
    shown = window.text.get("1.0", "end")
    assert "注文 12345 の確認" in shown and "電話の件" not in shown
    assert window.next_button["state"] == "disabled"
    window.copy_button.invoke()
    copied = home.root.clipboard_get()
    assert "12345" not in copied and "［非表示］" in copied and "見積の照合" in copied and "1件" in window.info["text"]
    window.previous_button.invoke()
    _loaded(home, window)
    assert "電話の件" in window.text.get("1.0", "end") and window.next_button["state"] == "normal"
    window.kinds["month"].invoke()
    _loaded(home, window)
    assert window.name["text"] == "2026年12月" and window.next_button["state"] == "disabled"
    # Two presses before the first answer arrives: neither is dropped.
    window.previous_button.invoke()
    window.previous_button.invoke()
    _loaded(home, window, "10月")
    assert window.name["text"] == "2026年10月" and window.copy_button["state"] == "disabled"
    window.next_button.invoke()
    window.next_button.invoke()
    window.next_button.invoke()
    _loaded(home, window, "12月")
    assert window.name["text"] == "2026年12月"


def test_window_keeps_the_period_on_screen_when_a_read_fails(desktop, filled, monkeypatch):
    board, clock = filled
    clock.day = 23
    monkeypatch.setattr("kaizenlog.work_home.Board", lambda cfg: board)
    home = desktop[0].workspace
    home.start(board.cfg)
    settle(home)
    home.review_button.invoke()
    window = home.review
    _loaded(home, window)
    shown, real = window.name["text"], work_review.read_review
    monkeypatch.setattr(work_review, "read_review", lambda *_: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
    window.previous_button.invoke()
    limit = monotonic() + 8
    while "読み込めませんでした" not in window.info["text"]:
        assert monotonic() < limit
        home.root.update()
    assert window.name["text"] == shown and window.copy_button["state"] == "normal"
    monkeypatch.setattr(work_review, "read_review", real)
    window.previous_button.invoke()
    _loaded(home, window)
    assert window.review.period == Period.around("week", date(2026, 12, 23)).moved(-1)
    assert "読み込めません" not in window.info["text"]
