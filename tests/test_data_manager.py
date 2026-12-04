# tests/test_data_manager.py
from data_manager import DataManager

# Tests for Tracked Stocks
def test_add_tracked_stock(db_manager):
    user_id = 12345
    symbol = "AAPL"
    
    # Test adding a new stock
    success = db_manager.add_tracked_stock(user_id, symbol)
    assert success is True
    
    stocks = db_manager.get_user_tracked_stocks(user_id)
    assert len(stocks) == 1
    assert stocks[0]['symbol'] == "AAPL"
    assert stocks[0]['quantity'] is None # Default

    # Test updating with portfolio data (UPSERT)
    success = db_manager.add_tracked_stock(user_id, symbol, quantity=10, purchase_price=150.0)
    assert success is True
    
    stocks = db_manager.get_user_tracked_stocks(user_id)
    assert len(stocks) == 1
    assert stocks[0]['symbol'] == "AAPL"
    assert stocks[0]['quantity'] == 10
    assert stocks[0]['purchase_price'] == 150.0

def test_remove_tracked_stock(db_manager):
    user_id = 12345
    symbol = "MSFT"
    db_manager.add_tracked_stock(user_id, symbol)
    
    success = db_manager.remove_tracked_stock(user_id, symbol)
    assert success is True
    
    stocks = db_manager.get_user_tracked_stocks(user_id)
    assert len(stocks) == 0

# Tests for Stock Alerts
def test_add_stock_alert(db_manager):
    user_id = 12345
    symbol = "TSLA"
    db_manager.add_tracked_stock(user_id, symbol) 
    
    success = db_manager.add_stock_alert(user_id, symbol, target_above=200.0)
    assert success is True
    
    alert = db_manager.get_stock_alert(user_id, symbol)
    assert alert is not None
    assert alert['target_above'] == 200.0
    assert alert['active_above'] == 1

    # Update alert
    success = db_manager.add_stock_alert(user_id, symbol, target_below=100.0)
    alert = db_manager.get_stock_alert(user_id, symbol)
    assert alert['target_above'] == 200.0 # Should persist
    assert alert['target_below'] == 100.0
    assert alert['active_below'] == 1

    # Clear alert
    success = db_manager.add_stock_alert(user_id, symbol, clear_above=True)
    alert = db_manager.get_stock_alert(user_id, symbol)
    assert alert['active_above'] == 0

# Tests for TV Subscriptions
def test_tv_subscriptions(db_manager):
    user_id = 999
    show_id = 123
    show_name = "Test Show"
    poster_path = "/path/to/poster.jpg"
    
    success = db_manager.add_tv_show_subscription(user_id, show_id, show_name, poster_path)
    assert success is True
    
    subs = db_manager.get_user_tv_subscriptions(user_id)
    assert len(subs) == 1
    assert subs[0]['show_tmdb_id'] == show_id
    assert subs[0]['show_name'] == show_name
    
    success = db_manager.remove_tv_show_subscription(user_id, show_id)
    assert success is True
    assert len(db_manager.get_user_tv_subscriptions(user_id)) == 0


def test_sent_episode_notifications(db_manager):
    user_id = 999
    show_id = 123
    other_show_id = 456
    db_manager.add_tv_show_subscription(user_id, show_id, "Test Show", "/path.jpg")
    db_manager.add_tv_show_subscription(user_id, other_show_id, "Other Show", "/other.jpg")

    # Initially not notified
    assert db_manager.has_user_been_notified_for_episode(user_id, show_id, "tvmaze:3599626") is False
    assert db_manager.has_user_been_notified_for_episode_by_number(user_id, show_id, 3, 8) is False

    # Add notification
    ok = db_manager.add_sent_episode_notification(user_id, show_id, "tvmaze:3599626", 3, 8)
    assert ok is True

    # Now notified by key and by season/episode number
    assert db_manager.has_user_been_notified_for_episode(user_id, show_id, "tvmaze:3599626") is True
    assert db_manager.has_user_been_notified_for_episode_by_number(user_id, show_id, 3, 8) is True
    assert db_manager.has_user_been_notified_for_episode_by_number(user_id, show_id, 3, 9) is False
    assert db_manager.has_user_been_notified_for_episode_by_number(user_id, other_show_id, 3, 8) is False


def test_legacy_episode_id_only_matches_the_same_show(db_manager):
    user_id = 999
    first_show = 123
    second_show = 456
    assert db_manager.add_tv_show_subscription(user_id, first_show, "First Show", None)
    assert db_manager.add_tv_show_subscription(user_id, second_show, "Second Show", None)
    assert db_manager.add_sent_episode_notification(user_id, first_show, 999, 2, 1)

    for episode_id in (999, "999", "tvmaze:999", "tmdb:999"):
        assert db_manager.has_user_been_notified_for_episode(user_id, first_show, episode_id)
        assert not db_manager.has_user_been_notified_for_episode(user_id, second_show, episode_id)

    assert db_manager.add_sent_episode_notification(user_id, first_show, "tvmaze:1000", 2, 2)
    assert db_manager.has_user_been_notified_for_episode(user_id, second_show, "tvmaze:1000")
    assert not db_manager.has_user_been_notified_for_episode(user_id, second_show, "tmdb:1000")


def test_sent_episode_notifications_migration_from_old_schema(tmp_path):
    import sqlite3
    from unittest.mock import patch
    from data_manager import DataManager

    db_file = tmp_path / "old_schema.db"
    conn = sqlite3.connect(db_file)
    # Create the old sent_episode_notifications schema without season_number/episode_number
    conn.execute("""
    CREATE TABLE sent_episode_notifications (
        user_id TEXT NOT NULL,
        show_tmdb_id INTEGER NOT NULL,
        episode_tmdb_id INTEGER NOT NULL,
        notified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (user_id, show_tmdb_id, episode_tmdb_id)
    )
    """)
    conn.commit()
    conn.close()

    # Initializing DataManager on this DB should trigger the migration
    with patch('data_manager.SQLITE_DB_PATH', str(db_file)):
        dm = DataManager()
        cols = dm._execute_query("PRAGMA table_info(sent_episode_notifications);", fetch_all=True)
        col_names = {c["name"] for c in cols}
        assert "season_number" in col_names
        assert "episode_number" in col_names

        # Insert and query with new columns must now succeed
        ok = dm.add_sent_episode_notification(111, 222, "tvmaze:999", 1, 2)
        assert ok is True
        assert dm.has_user_been_notified_for_episode(111, 222, "tvmaze:999") is True
        assert dm.has_user_been_notified_for_episode_by_number(111, 222, 1, 2) is True
        dm.close()


def test_games_duplicate_guard_by_steam_appid(db_manager):
    user_id = 7777
    first = db_manager.create_game_item(
        user_id,
        "Kingdom Come: Deliverance II",
        status="backlog",
        steam_appid=123,
        steam_url="https://store.steampowered.com/app/123",
    )
    assert isinstance(first, int)

    second = db_manager.create_game_item(
        user_id,
        "Kingdom Come Deliverance 2",
        status="backlog",
        steam_appid=123,
        steam_url="https://store.steampowered.com/app/123",
    )
    assert int(second) == int(first)


def test_games_duplicate_guard_by_exact_title_case_insensitive(db_manager):
    user_id = 8888
    first = db_manager.create_game_item(user_id, "ELDEN RING", status="backlog")
    assert isinstance(first, int)

    second = db_manager.create_game_item(user_id, "elden ring", status="backlog")
    assert int(second) == int(first)


def test_book_author_subscriptions(db_manager):
    guild_id = 111
    user_id = 222
    author_id = "OL23919A"
    author_name = "Agatha Christie"

    ok = db_manager.add_book_author_subscription(guild_id, user_id, author_id, author_name, None)
    assert ok is True

    subs = db_manager.get_user_book_author_subscriptions(guild_id, user_id)
    assert len(subs) == 1
    assert subs[0]["author_id"] == author_id
    assert subs[0]["author_name"] == author_name

    ok = db_manager.mark_author_work_seen(author_id, "OL82563W")
    assert ok is True
    seen = db_manager.get_seen_work_ids_for_author(author_id)
    assert "OL82563W" in seen

    ok = db_manager.remove_book_author_subscription(guild_id, user_id, author_id)
    assert ok is True
    subs2 = db_manager.get_user_book_author_subscriptions(guild_id, user_id)
    assert len(subs2) == 0


def test_habit_reminder_profile_default_and_set(db_manager):
    guild_id = 0
    user_id = 123
    habit_id = db_manager.create_habit(
        guild_id,
        user_id,
        "Test habit",
        [0, 1, 2, 3, 4],
        "18:00",
        "Europe/Warsaw",
        True,
        "2000-01-01 00:00:00",
    )
    assert isinstance(habit_id, int)

    h = db_manager.get_habit(guild_id, user_id, habit_id)
    assert h is not None
    # New default: catch-up (no nagging)
    assert (h.get("remind_profile") or "catchup") == "catchup"

    # Backwards-compatible: old value maps to new nagging profile.
    ok = db_manager.set_habit_reminder_profile(guild_id, user_id, habit_id, "aggressive")
    assert ok is True
    h2 = db_manager.get_habit(guild_id, user_id, habit_id)
    assert h2 is not None
    assert (h2.get("remind_profile") or "").lower() == "nag_aggressive"

    due = db_manager.list_due_habit_reminders("2100-01-01 00:00:00", 50)
    # Our habit is due (next_due_at is ancient), so it should show up and include profile.
    assert any((r.get("id") == habit_id and (r.get("remind_profile") or "").lower() == "nag_aggressive") for r in due)


def test_habit_reminder_profile_catchup_aliases(db_manager):
    guild_id = 0
    user_id = 124
    habit_id = db_manager.create_habit(
        guild_id,
        user_id,
        "Digest habit",
        [0, 1, 2, 3, 4],
        "18:00",
        "UTC",
        True,
        "2000-01-01 00:00:00",
    )
    assert isinstance(habit_id, int)

    ok = db_manager.set_habit_reminder_profile(guild_id, user_id, habit_id, "summary")
    assert ok is True
    h = db_manager.get_habit(guild_id, user_id, habit_id)
    assert h is not None
    assert (h.get("remind_profile") or "").lower() == "catchup"


def test_habit_reminder_profile_normal_maps_to_nag_normal(db_manager):
    guild_id = 0
    user_id = 125
    habit_id = db_manager.create_habit(
        guild_id,
        user_id,
        "Nag habit",
        [0, 1, 2, 3, 4],
        "18:00",
        "UTC",
        True,
        "2000-01-01 00:00:00",
    )
    assert isinstance(habit_id, int)

    ok = db_manager.set_habit_reminder_profile(guild_id, user_id, habit_id, "normal")
    assert ok is True
    h = db_manager.get_habit(guild_id, user_id, habit_id)
    assert h is not None
    assert (h.get("remind_profile") or "").lower() == "nag_normal"


def test_refresh_stale_habit_due_dates_advances_only_when_schedule_moved_on(db_manager):
    """
    `next_due_at` is allowed to be slightly in the past (overdue) for nagging,
    but should be advanced once the schedule has already moved on to the next occurrence.
    """
    guild_id = 0
    user_id = 6001
    # Daily habit due 18:00 UTC with an old due pointer.
    habit_id = db_manager.create_habit(
        guild_id,
        user_id,
        "Stale due",
        [0, 1, 2, 3, 4, 5, 6],
        "18:00",
        "UTC",
        True,
        "2025-12-21 18:00:00",
    )
    assert isinstance(habit_id, int)

    # Make it look like it has been nagging already.
    db_manager._execute_query(
        """
        UPDATE habits
        SET remind_level = 3,
            next_remind_at = '2025-12-22 00:00:00'
        WHERE guild_id = :gid AND user_id = :uid AND id = :id
        """,
        {"gid": str(guild_id), "uid": str(user_id), "id": int(habit_id)},
        commit=True,
    )

    # Not stale yet: before the next scheduled occurrence after 2025-12-21 18:00 (which is 2025-12-22 18:00).
    n0 = db_manager.refresh_stale_habit_due_dates_any_scope(user_id, now_utc="2025-12-22 10:00:00", limit=200)
    assert int(n0) == 0
    h0 = db_manager.get_habit(guild_id, user_id, habit_id)
    assert h0 is not None
    assert (h0.get("next_due_at") or "")[:19] == "2025-12-21 18:00:00"
    assert int(h0.get("remind_level") or 0) == 3  # unchanged
    assert (h0.get("next_remind_at") or "")[:19] == "2025-12-22 00:00:00"

    # Stale: now is past the next occurrence after the stored due date, so advance to next due after now.
    n1 = db_manager.refresh_stale_habit_due_dates_any_scope(user_id, now_utc="2025-12-24 12:00:00", limit=200)
    assert int(n1) == 1
    h1 = db_manager.get_habit(guild_id, user_id, habit_id)
    assert h1 is not None
    assert (h1.get("next_due_at") or "")[:19] == "2025-12-24 18:00:00"
    assert int(h1.get("remind_level") or 0) == 0
    assert h1.get("next_remind_at") is None


def test_record_habit_checkin_at_timestamp(db_manager):
    guild_id = 0
    user_id = 555
    habit_id = db_manager.create_habit(
        guild_id,
        user_id,
        "Backdate",
        [0, 1, 2, 3, 4, 5, 6],
        "18:00",
        "UTC",
        True,
        "2000-01-01 00:00:00",
    )
    assert isinstance(habit_id, int)

    checked_at = "2025-01-02 12:34:56"
    ok = db_manager.record_habit_checkin(guild_id, user_id, habit_id, "note", None, checked_at)
    assert ok is True

    row = db_manager._execute_query(
        "SELECT checked_in_at, note FROM habit_checkins WHERE habit_id = :hid AND user_id = :uid ORDER BY checked_in_at DESC LIMIT 1",
        {"hid": int(habit_id), "uid": str(int(user_id))},
        fetch_one=True,
    )
    assert row is not None
    assert (row.get("checked_in_at") or "")[:19] == checked_at


def test_habit_reminder_profile_migration_from_old_schema(tmp_path, monkeypatch):
    """
    Create an older `habits` table without `remind_profile`, then ensure DataManagerCore migrates it.
    """
    import sqlite3

    db_path = tmp_path / "old_schema.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE habits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                name TEXT NOT NULL,
                days_of_week TEXT NOT NULL,
                due_time_local TEXT,
                tz_name TEXT,
                due_time_utc TEXT NOT NULL DEFAULT '18:00',
                remind_enabled INTEGER NOT NULL DEFAULT 1,
                remind_level INTEGER NOT NULL DEFAULT 0,
                next_due_at TIMESTAMP,
                next_remind_at TIMESTAMP,
                last_checkin_at TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            INSERT INTO habits (guild_id, user_id, name, days_of_week, due_time_utc, remind_enabled, remind_level, next_due_at)
            VALUES ('0', '999', 'Old habit', '[0,1,2,3,4]', '18:00', 1, 0, '2000-01-01 00:00:00')
            """
        )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr("data_manager.SQLITE_DB_PATH", str(db_path))
    mgr = DataManager()
    try:
        cols = mgr._execute_query("PRAGMA table_info(habits);", fetch_all=True)
        col_names = [c.get("name") for c in cols if isinstance(c, dict)]
        assert "remind_profile" in col_names

        row = mgr._execute_query("SELECT remind_profile FROM habits WHERE user_id = '999' AND id = 1;", fetch_one=True)
        assert row is not None
        # New default after migration: catch-up (no nagging).
        assert (row.get("remind_profile") or "").lower() == "catchup"
    finally:
        mgr.close()


def test_habit_snooze_excludes_from_due_list(db_manager):
    guild_id = 0
    user_id = 321
    habit_id = db_manager.create_habit(
        guild_id,
        user_id,
        "Snooze me",
        [0, 1, 2, 3, 4],
        "18:00",
        "Europe/Warsaw",
        True,
        "2000-01-01 00:00:00",
    )
    assert isinstance(habit_id, int)

    # Sanity: it's due far in the future 'now'
    due0 = db_manager.list_due_habit_reminders("2100-01-01 00:00:00", 50)
    assert any(r.get("id") == habit_id for r in due0)

    # Snooze at 2099-12-31 noon UTC. This should skip the current due/overdue instance and
    # advance next_due_at to the next scheduled occurrence.
    res = db_manager.snooze_habit_for_day(guild_id, user_id, habit_id, "2099-12-31 12:00:00", "week", 1)
    assert res.get("ok") is True
    until_s = res.get("snoozed_until")
    assert isinstance(until_s, str) and len(until_s) >= 19

    # It should have advanced next_due_at and cleared snoozed_until (we are skipping, not time-pausing).
    h = db_manager.get_habit(guild_id, user_id, habit_id)
    assert h is not None
    assert (h.get("next_due_at") or "")[:19] == until_s[:19]
    assert h.get("snoozed_until") is None

    # Before the new next_due_at => not due for reminders
    from datetime import datetime, timedelta

    until_dt = datetime.strptime(until_s[:19], "%Y-%m-%d %H:%M:%S")
    before_s = (until_dt - timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S")
    due1 = db_manager.list_due_habit_reminders(before_s, 50)
    assert not any(r.get("id") == habit_id for r in due1)

    # At the new next_due_at, it should be due again.
    due2 = db_manager.list_due_habit_reminders(until_s, 50)
    assert any(r.get("id") == habit_id for r in due2)


def test_habit_snooze_before_due_skips_next_occurrence(db_manager):
    """
    If a habit's next_due_at is in the future (i.e., it is not due yet),
    snoozing should skip the upcoming occurrence by advancing next_due_at.
    """
    guild_id = 0
    user_id = 4242
    # Daily habit due 18:00 UTC
    habit_id = db_manager.create_habit(
        guild_id,
        user_id,
        "Skip next",
        [0, 1, 2, 3, 4, 5, 6],
        "18:00",
        "UTC",
        True,
        "2100-01-01 18:00:00",
    )
    assert isinstance(habit_id, int)

    # Snooze in the morning before it's due
    res = db_manager.snooze_habit_for_day(guild_id, user_id, habit_id, "2100-01-01 10:00:00", "week", 1)
    assert res.get("ok") is True

    # next_due_at should move to the next day at 18:00 UTC
    h = db_manager.get_habit(guild_id, user_id, habit_id)
    assert h is not None
    assert (h.get("next_due_at") or "").startswith("2100-01-02 18:00:00")

    # It should NOT be due the same day at 19:00 UTC anymore
    due_same_day = db_manager.list_due_habit_reminders("2100-01-01 19:00:00", 50)
    assert not any(r.get("id") == habit_id for r in due_same_day)

    # It becomes due at the new next_due_at
    due_next = db_manager.list_due_habit_reminders("2100-01-02 18:00:00", 50)
    assert any(r.get("id") == habit_id for r in due_next)


def test_habit_snooze_unlimited_and_logged(db_manager):
    guild_id = 0
    user_id = 9876
    habit_id = db_manager.create_habit(
        guild_id,
        user_id,
        "Unlimited snooze",
        [0, 1, 2, 3, 4, 5, 6],
        "18:00",
        "UTC",
        True,
        "2000-01-01 00:00:00",
    )
    assert isinstance(habit_id, int)

    # Snooze twice in the same day (previously could be limited by period cooldown).
    res1 = db_manager.snooze_habit_for_day(guild_id, user_id, habit_id, "2025-01-08 12:00:00", "week", 1)
    assert res1.get("ok") is True
    res2 = db_manager.snooze_habit_for_day(guild_id, user_id, habit_id, "2025-01-08 12:05:00", "week", 1)
    assert res2.get("ok") is True

    row = db_manager._execute_query(
        "SELECT COUNT(1) AS c FROM habit_snoozes WHERE habit_id = :hid AND guild_id = :gid AND user_id = :uid",
        {"hid": int(habit_id), "gid": str(guild_id), "uid": str(user_id)},
        fetch_one=True,
    )
    assert isinstance(row, dict)
    assert int(row.get("c") or 0) == 2


def test_habit_snooze_counts_in_stats(db_manager):
    guild_id = 0
    user_id = 9877
    habit_id = db_manager.create_habit(
        guild_id,
        user_id,
        "Snooze stats",
        [0, 1, 2, 3, 4, 5, 6],
        "18:00",
        "UTC",
        True,
        "2000-01-01 00:00:00",
    )
    assert isinstance(habit_id, int)

    res1 = db_manager.snooze_habit_for_day(guild_id, user_id, habit_id, "2025-01-08 12:00:00", "week", 1)
    assert res1.get("ok") is True
    res2 = db_manager.snooze_habit_for_day(guild_id, user_id, habit_id, "2025-01-09 12:00:00", "week", 1)
    assert res2.get("ok") is True

    stats = db_manager.get_habit_stats(guild_id, user_id, habit_id, days=7, now_utc="2025-01-10 12:00:00")
    assert isinstance(stats, dict)
    assert int(stats.get("total_snoozes") or 0) == 2
    assert int(stats.get("snoozes_in_range") or 0) == 2


def test_habit_snooze_migration_from_old_schema(tmp_path, monkeypatch):
    """
    Create an older `habits` table without snooze columns, then ensure DataManagerCore migrates it.
    """
    import sqlite3

    db_path = tmp_path / "old_schema_snooze.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE habits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                name TEXT NOT NULL,
                days_of_week TEXT NOT NULL,
                due_time_local TEXT,
                tz_name TEXT,
                due_time_utc TEXT NOT NULL DEFAULT '18:00',
                remind_enabled INTEGER NOT NULL DEFAULT 1,
                remind_profile TEXT NOT NULL DEFAULT 'normal',
                remind_level INTEGER NOT NULL DEFAULT 0,
                next_due_at TIMESTAMP,
                next_remind_at TIMESTAMP,
                last_checkin_at TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            INSERT INTO habits (guild_id, user_id, name, days_of_week, due_time_utc, remind_enabled, remind_level, next_due_at)
            VALUES ('0', '777', 'Old habit 2', '[0,1,2,3,4]', '18:00', 1, 0, '2000-01-01 00:00:00')
            """
        )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr("data_manager.SQLITE_DB_PATH", str(db_path))
    mgr = DataManager()
    try:
        cols = mgr._execute_query("PRAGMA table_info(habits);", fetch_all=True)
        col_names = [c.get("name") for c in cols if isinstance(c, dict)]
        assert "snoozed_until" in col_names
        assert "paused_from" in col_names
        assert "paused_until" in col_names
        assert "last_snooze_at" in col_names
        assert "last_snooze_period" in col_names

        # Default for new column should exist (week)
        row = mgr._execute_query("SELECT last_snooze_period FROM habits WHERE user_id = '777' AND id = 1;", fetch_one=True)
        assert row is not None
        assert (row.get("last_snooze_period") or "").lower() == "week"
    finally:
        mgr.close()


def test_habit_vacation_advances_next_due_and_suppresses_due_list(db_manager):
    guild_id = 0
    user_id = 6060
    habit_id = db_manager.create_habit(
        guild_id,
        user_id,
        "Vacation habit",
        [0, 1, 2, 3, 4, 5, 6],
        "18:00",
        "UTC",
        True,
        "2000-01-01 00:00:00",
    )
    assert isinstance(habit_id, int)

    res = db_manager.set_habit_vacation(guild_id, user_id, days=3, now_utc="2100-01-01 10:00:00")
    assert isinstance(res, dict) and res.get("ok") is True
    assert (res.get("paused_until") or "")[:19] == "2100-01-04 10:00:00"

    h = db_manager.get_habit(guild_id, user_id, habit_id)
    assert h is not None
    assert (h.get("paused_until") or "")[:19] == "2100-01-04 10:00:00"
    assert (h.get("next_due_at") or "")[:19] == "2100-01-04 18:00:00"

    due_during = db_manager.list_due_habit_reminders("2100-01-02 12:00:00", 50)
    assert not any(r.get("id") == habit_id for r in due_during)

    due_after = db_manager.list_due_habit_reminders("2100-01-04 18:00:00", 50)
    assert any(r.get("id") == habit_id for r in due_after)


def test_habit_stats_exclude_paused_days_and_checkins(db_manager):
    guild_id = 0
    user_id = 6061
    habit_id = db_manager.create_habit(
        guild_id,
        user_id,
        "Vacation stats",
        [0, 1, 2, 3, 4, 5, 6],
        "18:00",
        "UTC",
        True,
        "2100-01-01 18:00:00",
    )
    assert isinstance(habit_id, int)

    # Pause Jan 2 (00:00) .. Jan 4 (00:00) UTC (2 days).
    res = db_manager.set_habit_vacation(guild_id, user_id, days=2, now_utc="2100-01-02 00:00:00")
    assert isinstance(res, dict) and res.get("ok") is True

    # One check-in on Jan 1 (counts), one check-in on Jan 2 (should be ignored by stats since paused day).
    db_manager._execute_query(
        """
        INSERT INTO habit_checkins (habit_id, guild_id, user_id, checked_in_at, note)
        VALUES (:hid, :gid, :uid, :ts, 't1')
        """,
        {"hid": int(habit_id), "gid": str(guild_id), "uid": str(user_id), "ts": "2100-01-01 18:00:00"},
        commit=True,
    )
    db_manager._execute_query(
        """
        INSERT INTO habit_checkins (habit_id, guild_id, user_id, checked_in_at, note)
        VALUES (:hid, :gid, :uid, :ts, 't2')
        """,
        {"hid": int(habit_id), "gid": str(guild_id), "uid": str(user_id), "ts": "2100-01-02 18:00:00"},
        commit=True,
    )

    stats = db_manager.get_habit_stats(guild_id, user_id, habit_id, days=4, now_utc="2100-01-04 12:00:00")
    assert isinstance(stats, dict)
    # Range local dates: Jan 1..Jan 4 (4 scheduled), but Jan 2-3 are paused => scheduled_days=2.
    assert int(stats.get("scheduled_days") or 0) == 2
    # Only Jan 1 counts as completed (Jan 2 is paused).
    assert int(stats.get("completed_days") or 0) == 1


def test_habit_edit_updates_name_and_clears_snooze(db_manager):
    guild_id = 0
    user_id = 555
    habit_id = db_manager.create_habit(
        guild_id,
        user_id,
        "Old name",
        [0, 1, 2, 3, 4],
        "18:00",
        "Europe/Warsaw",
        True,
        "2100-01-01 00:00:00",
    )
    assert isinstance(habit_id, int)

    # Snooze it, then "edit" schedule and clear any snooze state.
    # Snoozing now skips to the next scheduled occurrence (advances next_due_at) and keeps snoozed_until cleared.
    res = db_manager.snooze_habit_for_day(guild_id, user_id, habit_id, "2100-01-02 12:00:00", "week", 1)
    assert res.get("ok") is True

    h1 = db_manager.get_habit(guild_id, user_id, habit_id)
    assert h1 is not None
    assert h1.get("snoozed_until") is None
    assert isinstance(h1.get("next_due_at"), str) and len((h1.get("next_due_at") or "")) >= 19

    ok = db_manager.set_habit_schedule_and_due(
        guild_id,
        user_id,
        habit_id,
        name="New name",
        days_of_week=[0],  # only Mondays
        next_due_at_utc="2100-01-03 00:00:00",
        clear_snoozed_until=True,
        clear_next_remind_at=True,
        remind_level=0,
    )
    assert ok is True

    h2 = db_manager.get_habit(guild_id, user_id, habit_id)
    assert h2 is not None
    assert h2.get("name") == "New name"
    assert h2.get("snoozed_until") is None


def test_habit_edit_can_update_remind_profile_via_set_habit_schedule_and_due(db_manager):
    guild_id = 0
    user_id = 556
    habit_id = db_manager.create_habit(
        guild_id,
        user_id,
        "Profile test",
        [0, 1, 2, 3, 4],
        "18:00",
        "Europe/Warsaw",
        True,
        "2100-01-01 00:00:00",
    )
    assert isinstance(habit_id, int)

    ok = db_manager.set_habit_schedule_and_due(guild_id, user_id, habit_id, remind_profile="aggressive")
    assert ok is True
    h = db_manager.get_habit(guild_id, user_id, habit_id)
    assert h is not None
    # Backwards-compatible input maps to new opt-in nag profile.
    assert (h.get("remind_profile") or "").lower() == "nag_aggressive"


def test_habit_stats_streak_and_completion_rate(db_manager):
    """
    Deterministic habit stats test using UTC timezone and manually inserted checkins.
    """
    guild_id = 0
    user_id = 9001
    habit_id = db_manager.create_habit(
        guild_id,
        user_id,
        "Stats habit",
        [0, 1, 2, 3, 4],  # Mon-Fri
        "18:00",
        "UTC",
        True,
        "2000-01-01 00:00:00",
    )
    assert isinstance(habit_id, int)

    # Force tz_name to UTC for deterministic local-day bucketing.
    db_manager._execute_query(
        "UPDATE habits SET tz_name = 'UTC' WHERE guild_id = :guild_id AND user_id = :user_id AND id = :id",
        {"guild_id": str(guild_id), "user_id": str(user_id), "id": int(habit_id)},
        commit=True,
    )

    # Insert 5 consecutive weekday checkins (Mon..Fri)
    for day in ["2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09", "2025-01-10"]:
        db_manager._execute_query(
            """
            INSERT INTO habit_checkins (habit_id, guild_id, user_id, checked_in_at, note)
            VALUES (:habit_id, :guild_id, :user_id, :checked_in_at, NULL)
            """,
            {
                "habit_id": int(habit_id),
                "guild_id": str(guild_id),
                "user_id": str(user_id),
                "checked_in_at": f"{day} 10:00:00",
            },
            commit=True,
        )

    stats = db_manager.get_habit_stats(guild_id, user_id, habit_id, days=7, now_utc="2025-01-10 12:00:00")
    assert isinstance(stats, dict)

    # In the last 7 days (2025-01-04..2025-01-10), scheduled days are Mon-Fri => 5.
    assert int(stats.get("scheduled_days") or 0) == 5
    assert int(stats.get("completed_days") or 0) == 5
    assert float(stats.get("completion_rate") or 0.0) == 1.0

    # Streaks over scheduled days only
    assert int(stats.get("current_streak") or 0) == 5
    assert int(stats.get("best_streak") or 0) >= 5


def test_todo_stats_counts_streak_and_avg_time(db_manager):
    guild_id = 0
    user_id = 4242

    # Insert 2 done tasks on consecutive days, plus 1 open task.
    # Note: we insert explicit created_at/done_at for deterministic stats.
    db_manager._execute_query(
        """
        INSERT INTO todo_items (guild_id, user_id, content, is_done, created_at, done_at, remind_enabled, remind_level, next_remind_at)
        VALUES ('0', :user_id, 't1', 1, '2025-01-01 10:00:00', '2025-01-01 12:00:00', 0, 0, NULL)
        """,
        {"user_id": str(user_id)},
        commit=True,
    )
    db_manager._execute_query(
        """
        INSERT INTO todo_items (guild_id, user_id, content, is_done, created_at, done_at, remind_enabled, remind_level, next_remind_at)
        VALUES ('0', :user_id, 't2', 1, '2025-01-02 09:00:00', '2025-01-02 21:00:00', 0, 0, NULL)
        """,
        {"user_id": str(user_id)},
        commit=True,
    )
    db_manager._execute_query(
        """
        INSERT INTO todo_items (guild_id, user_id, content, is_done, created_at, done_at, remind_enabled, remind_level, next_remind_at)
        VALUES ('0', :user_id, 'open', 0, '2025-01-02 08:00:00', NULL, 0, 0, NULL)
        """,
        {"user_id": str(user_id)},
        commit=True,
    )

    stats = db_manager.get_todo_stats(guild_id, user_id, days=3, now_utc="2025-01-03 12:00:00")
    assert isinstance(stats, dict)
    assert int(stats.get("open_count") or 0) == 1
    assert int(stats.get("done_count") or 0) == 2
    assert int(stats.get("total_count") or 0) == 3

    # Range 2025-01-01..2025-01-03 includes 2 created + 2 done + 1 extra created(open) => created_in_range=3, done_in_range=2
    assert int(stats.get("created_in_range") or 0) == 3
    assert int(stats.get("done_in_range") or 0) == 2

    # Done streak: last day (01-03) has 0 done => current streak 0, best streak 2
    assert int(stats.get("current_done_streak_days") or 0) == 0
    assert int(stats.get("best_done_streak_days") or 0) == 2

    # Avg time-to-done: (2h + 12h)/2 = 7h
    avg = stats.get("avg_hours_to_done")
    assert avg is not None
    assert abs(float(avg) - 7.0) < 0.01


def test_list_users_with_productivity_data_and_list_habits_any_scope(db_manager):
    # Two users, one with todo, one with habit
    db_manager._execute_query(
        """
        INSERT INTO todo_items (guild_id, user_id, content, is_done, created_at, done_at, remind_enabled, remind_level, next_remind_at)
        VALUES ('0', '101', 't', 0, '2025-01-01 00:00:00', NULL, 0, 0, NULL)
        """,
        commit=True,
    )
    hid = db_manager.create_habit(0, 202, "h", [0], "18:00", "UTC", True, "2025-01-01 00:00:00")
    assert isinstance(hid, int)

    uids = db_manager.list_users_with_productivity_data(100)
    assert 101 in uids
    assert 202 in uids

    habits = db_manager.list_habits_any_scope(202, 10)
    assert any(int(h.get("id") or 0) == hid for h in habits)


def test_list_todo_items_any_scope(db_manager):
    # Two different guild scopes for the same user.
    user_id = 303
    db_manager._execute_query(
        """
        INSERT INTO todo_items (guild_id, user_id, content, is_done, created_at, done_at, remind_enabled, remind_level, next_remind_at)
        VALUES ('0', :user_id, 'dm', 0, '2025-01-01 00:00:00', NULL, 0, 0, NULL)
        """,
        {"user_id": str(user_id)},
        commit=True,
    )
    db_manager._execute_query(
        """
        INSERT INTO todo_items (guild_id, user_id, content, is_done, created_at, done_at, remind_enabled, remind_level, next_remind_at)
        VALUES ('999', :user_id, 'server', 0, '2025-01-01 00:00:00', NULL, 0, 0, NULL)
        """,
        {"user_id": str(user_id)},
        commit=True,
    )

    items = db_manager.list_todo_items_any_scope(user_id, include_done=False, limit=10)
    assert isinstance(items, list)
    guild_ids = {str(i.get("guild_id")) for i in items}
    assert "0" in guild_ids
    assert "999" in guild_ids


def test_get_habits_overall_stats(db_manager):
    user_id = 404
    guild_id = 0

    # Two simple UTC habits, both scheduled daily for 3 days window (2025-01-01..2025-01-03).
    h1 = db_manager.create_habit(guild_id, user_id, "h1", [0, 1, 2, 3, 4, 5, 6], "18:00", "UTC", True, "2025-01-01 00:00:00")
    h2 = db_manager.create_habit(guild_id, user_id, "h2", [0, 1, 2, 3, 4, 5, 6], "18:00", "UTC", True, "2025-01-01 00:00:00")
    assert isinstance(h1, int)
    assert isinstance(h2, int)

    # Check-in for h1 on Jan 1 and Jan 2 => completed_days=2 in 3-day window
    db_manager._execute_query(
        "INSERT INTO habit_checkins (habit_id, guild_id, user_id, checked_in_at, note) VALUES (:hid, :gid, :uid, :ts, NULL)",
        {"hid": int(h1), "gid": str(guild_id), "uid": str(user_id), "ts": "2025-01-01 12:00:00"},
        commit=True,
    )
    db_manager._execute_query(
        "INSERT INTO habit_checkins (habit_id, guild_id, user_id, checked_in_at, note) VALUES (:hid, :gid, :uid, :ts, NULL)",
        {"hid": int(h1), "gid": str(guild_id), "uid": str(user_id), "ts": "2025-01-02 12:00:00"},
        commit=True,
    )
    # Check-in for h2 on Jan 3 => completed_days=1 in 3-day window
    db_manager._execute_query(
        "INSERT INTO habit_checkins (habit_id, guild_id, user_id, checked_in_at, note) VALUES (:hid, :gid, :uid, :ts, NULL)",
        {"hid": int(h2), "gid": str(guild_id), "uid": str(user_id), "ts": "2025-01-03 12:00:00"},
        commit=True,
    )

    overall = db_manager.get_habits_overall_stats(guild_id, user_id, days=3, now_utc="2025-01-03 12:00:00", limit_habits=50)
    assert isinstance(overall, dict)
    assert int(overall.get("habits_with_stats") or 0) == 2
    assert int(overall.get("total_scheduled_days") or 0) == 6  # 2 habits * 3 days each (daily schedule)
    assert int(overall.get("total_completed_days") or 0) == 3  # 2 + 1
    rate = float(overall.get("overall_completion_rate") or 0.0)
    assert abs(rate - 0.5) < 0.001


def test_get_habit_stats_does_not_count_days_before_created_at(db_manager):
    # Habit created on Jan 3 should not count scheduled days for Jan 1-2 even if we ask for last 3 days.
    user_id = 505
    guild_id = 0

    hid = db_manager.create_habit(guild_id, user_id, "h", [0, 1, 2, 3, 4, 5, 6], "18:00", "UTC", True, "2025-01-03 00:00:00")
    assert isinstance(hid, int)

    # Force created_at to Jan 03 (UTC) in the DB so the test is deterministic.
    db_manager._execute_query(
        "UPDATE habits SET created_at = '2025-01-03 00:00:00' WHERE id = :id",
        {"id": int(hid)},
        commit=True,
    )

    # One check-in on Jan 03.
    db_manager._execute_query(
        "INSERT INTO habit_checkins (habit_id, guild_id, user_id, checked_in_at, note) VALUES (:hid, :gid, :uid, :ts, NULL)",
        {"hid": int(hid), "gid": str(guild_id), "uid": str(user_id), "ts": "2025-01-03 12:00:00"},
        commit=True,
    )

    stats = db_manager.get_habit_stats(guild_id, user_id, int(hid), days=3, now_utc="2025-01-03 12:00:00")
    assert isinstance(stats, dict)
    assert int(stats.get("scheduled_days") or 0) == 1
    assert int(stats.get("completed_days") or 0) == 1


def test_get_habit_stats_all_time_since_created_at(db_manager):
    user_id = 606
    guild_id = 0

    hid = db_manager.create_habit(guild_id, user_id, "h", [0, 1, 2, 3, 4, 5, 6], "18:00", "UTC", True, "2025-01-01 00:00:00")
    assert isinstance(hid, int)

    # Created on Jan 03, now is Jan 05 -> all-time window should be Jan 03..Jan 05 (3 scheduled days).
    db_manager._execute_query(
        "UPDATE habits SET created_at = '2025-01-03 00:00:00' WHERE id = :id",
        {"id": int(hid)},
        commit=True,
    )

    stats = db_manager.get_habit_stats(guild_id, user_id, int(hid), days=None, now_utc="2025-01-05 12:00:00")
    assert isinstance(stats, dict)
    assert int(stats.get("scheduled_days") or 0) == 3


def test_create_and_fire_oneoff_reminder(db_manager):
    guild_id = 0
    channel_id = 0
    user_id = 1234

    rid = db_manager.create_reminder(guild_id, channel_id, user_id, "test", "2025-01-01 00:00:00", None)
    assert isinstance(rid, int)

    due = db_manager.list_due_reminders("2025-01-01 00:00:01", 50)
    assert any(int(r.get("id") or 0) == rid for r in due)

    ok = db_manager.complete_oneoff_reminder(rid)
    assert ok is True

    due2 = db_manager.list_due_reminders("2025-01-01 00:00:02", 50)
    assert not any(int(r.get("id") or 0) == rid for r in due2)


def test_repeating_reminder_bump(db_manager):
    rid = db_manager.create_reminder(0, 0, 5678, "repeat", "2025-01-01 00:00:00", 60)
    assert isinstance(rid, int)

    due = db_manager.list_due_reminders("2025-01-01 00:00:05", 50)
    assert any(int(r.get("id") or 0) == rid for r in due)

    ok = db_manager.bump_reminder_after_send(rid, next_trigger_at_utc="2025-01-01 00:01:00")
    assert ok is True

    # Not due before the new trigger time
    due2 = db_manager.list_due_reminders("2025-01-01 00:00:59", 50)
    assert not any(int(r.get("id") or 0) == rid for r in due2)

    # Due again at/after
    due3 = db_manager.list_due_reminders("2025-01-01 00:01:00", 50)
    assert any(int(r.get("id") or 0) == rid for r in due3)


def test_sqlite_pragmas(db_manager):
    res = db_manager._execute_query("PRAGMA foreign_keys;", fetch_one=True)
    assert res is not None
    assert res.get("foreign_keys") == 1


def test_backup_db(db_manager, tmp_path):
    # Insert test data
    db_manager.add_tracked_stock(999, "NVDA", quantity=5, purchase_price=120.0)
    backup_file = str(tmp_path / "backup_test.db")
    ok = db_manager.backup_db(backup_file)
    assert ok is True

    # Verify backup contains the test data
    import sqlite3
    conn = sqlite3.connect(backup_file)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT symbol, quantity FROM tracked_stocks WHERE user_id = '999';")
    row = cursor.fetchone()
    assert row is not None
    assert row["symbol"] == "NVDA"
    assert row["quantity"] == 5.0
    conn.close()

