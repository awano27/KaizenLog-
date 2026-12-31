"""Return times: chosen in one press, shown first when due, and gone once the job moves on."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from kaizenlog import work_return
from kaizenlog.config import Config
from kaizenlog.workspace import Board, Conflict
from tests import test_workspace_home

desktop = test_workspace_home.desktop
settle = test_workspace_home.settle

TOKYO = ZoneInfo("Asia/Tokyo")
FRIDAY = datetime(2026, 12, 25, 16, 20, 35, tzinfo=TOKYO)


class Clock:
    def __init__(self):
        self.now = FRIDAY

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def board(tmp_path, clock):
    return Board(Config(vault_dir=tmp_path, timezone="Asia/Tokyo"), clock)


@pytest.fixture
def home(desktop, tmp_path, clock, monkeypatch):
    monkeypatch.setattr("kaizenlog.work_home.Board", lambda cfg: Board(cfg, clock))
    home = desktop[0].workspace
    home.start(Config(vault_dir=tmp_path, timezone="Asia/Tokyo"))
    settle(home)
    return home


def _add(home, text):
    home.memo.insert(0, text)
    home.save_button.invoke()
    settle(home)


def _rows(home):
    return [
        [child["text"] for child in item.winfo_children()[0].winfo_children()]
        for item in home.list.body.winfo_children()
    ]


def test_presets_and_labels_follow_the_calendar():
    assert [at for _, at in work_return.presets(FRIDAY)] == [
        datetime(2026, 12, 25, 17, 20, tzinfo=TOKYO), datetime(2026, 12, 26, 9, tzinfo=TOKYO),
    ]
    today = FRIDAY.date()
    assert work_return.describe(FRIDAY, today) == "今日 16:20"
    assert work_return.describe(FRIDAY - timedelta(days=1), today) == "昨日 16:20"
    assert work_return.describe(datetime(2026, 12, 28, 9, 5, tzinfo=TOKYO), today) == "12/28(月) 9:05"


def test_one_hour_later_is_a_real_hour_when_clocks_change():
    zone = ZoneInfo("America/New_York")
    before = datetime(2026, 11, 1, 1, 30, tzinfo=zone)
    later = work_return.presets(before)[0][1]
    assert later.timestamp() - before.timestamp() == 3600


@pytest.mark.parametrize("text", ["", "9", "25:00", "9:00:00", "朝"])
def test_unreadable_time_is_refused(text):
    with pytest.raises(ValueError, match="9:30"):
        work_return.parse(date(2026, 12, 28), text, FRIDAY)


def test_typed_time_accepts_full_width_and_must_be_in_the_future():
    assert work_return.parse(date(2026, 12, 28), " ９：３０ ", FRIDAY) == datetime(2026, 12, 28, 9, 30, tzinfo=TOKYO)
    with pytest.raises(ValueError, match="今より後"):
        work_return.parse(FRIDAY.date(), "16:20", FRIDAY)


def test_time_ends_when_the_job_is_resumed_and_does_not_come_back(board, clock):
    task = board.create("見積")
    work_return.choose(board, task, FRIDAY + timedelta(hours=1))
    task = board.edit(task, title="見積書")
    assert set(work_return.load(board)) == {task.id}
    active = board.resume(task)
    assert not work_return.load(board)
    with pytest.raises(ValueError):
        work_return.choose(board, active, FRIDAY + timedelta(hours=1))
    paused = board.pause(active)
    assert not work_return.load(board)
    work_return.choose(board, paused, FRIDAY + timedelta(hours=2))
    assert work_return.load(board) == {task.id: FRIDAY + timedelta(hours=2)}
    work_return.choose(board, paused, None)
    assert not work_return.load(board)


def test_choosing_a_time_adds_no_history_and_deleting_the_job_erases_it(board):
    task = board.create("見積")
    work_return.choose(board, task, FRIDAY + timedelta(hours=1))
    assert board.tasks() == (task,) and len(board.history(task.id)) == 1
    board.delete(task)
    with board._connection() as db:
        assert not db.execute("SELECT * FROM work_returns").fetchall()


def test_an_outdated_window_or_a_past_time_changes_nothing(board):
    stale = board.create("見積")
    board.edit(stale, title="見積書")
    with pytest.raises(Conflict):
        work_return.choose(board, stale, FRIDAY + timedelta(hours=1))
    with pytest.raises(ValueError):
        work_return.choose(board, board.tasks()[0], FRIDAY)
    assert not work_return.load(board)


def test_reading_an_empty_store_creates_nothing(board, tmp_path):
    assert work_return.load(board) == {} and not list(tmp_path.iterdir())


def test_one_press_sets_the_time_and_keeps_undo(home):
    _add(home, "見積")
    assert list(home.return_buttons) == ["日時を指定…", "明日 9:00", "1時間後"]
    home.return_buttons["1時間後"].invoke()
    settle(home)
    settle(home)
    assert "今日 17:20" in home.status["text"] and "戻る時刻　今日 17:20" in _rows(home)[0]
    assert list(home.return_buttons) == ["取り消す", "変更…"]
    assert home.undo_button.winfo_manager()
    home.return_buttons["取り消す"].invoke()
    settle(home)
    settle(home)
    assert not work_return.load(home.board)
    home.undo_button.invoke()
    settle(home)
    settle(home)
    assert not home.board.tasks()


def test_due_job_moves_to_the_top_once_and_spares_typed_text(home, clock):
    _add(home, "先に戻る")
    home.return_buttons["1時間後"].invoke()
    settle(home)
    settle(home)
    _add(home, "あとの作業")
    home.check_entry.insert(0, "入力の途中")
    field, told = home.check_entry, []
    home.announce = lambda tasks: told.append([t.title for t in tasks])
    home._watch_returns()
    assert not told and "あとの作業" in _rows(home)[0]
    clock.now += timedelta(hours=1)
    home._watch_returns()
    home._watch_returns()
    assert told == [["先に戻る"]]
    assert "先に戻る" in _rows(home)[0] and "戻る時刻です" in _rows(home)[0]
    assert home.check_entry is field and field.get() == "入力の途中" and home.selected.title == "あとの作業"


def test_due_job_is_selected_at_the_next_start_without_an_announcement(home, clock):
    _add(home, "先に戻る")
    home.return_buttons["1時間後"].invoke()
    settle(home)
    settle(home)
    _add(home, "あとの作業")
    clock.now += timedelta(hours=2)
    told = []
    home.announce = told.append
    home.start(home.board.cfg)
    settle(home)
    home._watch_returns()
    assert home.selected.title == "先に戻る" and not told
    assert list(home.return_buttons) == ["取り消す", "日時を指定…", "明日 9:00", "1時間後"]
    home.return_buttons["明日 9:00"].invoke()
    settle(home)
    settle(home)
    assert work_return.load(home.board) == {home.selected.id: datetime(2026, 12, 26, 9, tzinfo=TOKYO)}


def test_notice_names_the_job_unless_its_name_looks_private():
    clean = lambda text: "［非表示］" if any(c.isdigit() for c in text) else text  # noqa: E731
    assert work_return.notice(["見積の照合"], clean) == "「見積の照合」"
    assert work_return.notice(["見積の照合", "注文 12345", "電話"], clean) == "「見積の照合」　ほか2件"
    assert work_return.notice(["注文 12345", "電話"], clean) == "戻る時刻になった作業が2件あります。"
    long = work_return.notice(["長" * 60], clean)
    assert len(long) == 42 and long.endswith("…」")


def test_picker_starts_next_monday_and_reports_a_bad_time_in_place(home):
    _add(home, "見積")
    home.return_buttons["日時を指定…"].invoke()
    picker = home.return_picker
    assert picker.day.get() == "12/28(月)" and picker.clock.get() == "9:00"
    picker.clock.set("あさ")
    picker.save_button.invoke()
    assert picker.win.winfo_exists() and "9:30" in picker.info["text"]
    picker.clock.set("13:15")
    picker.save_button.invoke()
    settle(home)
    settle(home)
    assert work_return.load(home.board) == {home.selected.id: datetime(2026, 12, 28, 13, 15, tzinfo=TOKYO)}
