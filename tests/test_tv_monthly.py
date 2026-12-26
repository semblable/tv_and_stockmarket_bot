import asyncio
from datetime import datetime, date, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, AsyncMock, patch

import pytest

from cogs.tv_shows import TVShows
from utils.timezone_utils import tzinfo_from_name


def test_build_monthly_schedule_embed_with_episodes():
    episodes = [
        {
            "show_name": "Silo",
            "show_id": 125988,
            "season_number": 3,
            "episode_number": 9,
            "episode_name": "Farewell",
            "air_date": "2026-08-28",
            "air_date_obj": date(2026, 8, 28),
            "air_datetime_utc": "2026-08-28T12:00:00+00:00",
            "rating": 8.5,
            "source": "TVMaze",
        },
        {
            "show_name": "Ted Lasso",
            "show_id": 97546,
            "season_number": 4,
            "episode_number": 4,
            "episode_name": "Greyhounds' Day Off",
            "air_date": "2026-08-26",
            "air_date_obj": date(2026, 8, 26),
            "air_datetime_utc": "2026-08-26T12:00:00+00:00",
            "rating": 9.0,
            "source": "TVMaze",
        },
    ]

    message = TVShows._build_monthly_schedule_message(2026, 8, episodes)
    assert set(message) == {"embed"}
    embed = message["embed"]
    assert "August 2026" in embed.title
    assert "**2** episode(s)" in embed.description
    assert len(embed.fields) == 2
    # Date headers
    assert any("Aug 26" in f.name for f in embed.fields)
    assert any("Aug 28" in f.name for f in embed.fields)


def test_build_monthly_schedule_embed_empty():
    message = TVShows._build_monthly_schedule_message(2026, 9, [])
    assert set(message) == {"embed"}
    embed = message["embed"]
    assert "September 2026" in embed.title
    assert "No new episodes scheduled" in embed.description
    assert len(embed.fields) == 0


def _calendar_episodes(days, episodes_per_day, title_padding):
    return [
        {
            "show_name": "Test Show",
            "season_number": 1,
            "episode_number": number,
            "episode_name": f"Release {day:02d}-{number:02d}{'x' * title_padding}",
            "air_date_obj": date(2026, 9, day),
        }
        for day in range(1, days + 1)
        for number in range(1, episodes_per_day + 1)
    ]


@pytest.mark.parametrize("schedule", [(26, 1, 0), (10, 1, 650), (1, 12, 100)], ids=["field-count", "embed-length", "field-length"])
def test_oversized_monthly_calendar_attaches_the_full_schedule(schedule):
    episodes = _calendar_episodes(*schedule)
    message = TVShows._build_monthly_schedule_message(2026, 9, episodes)
    assert len(message["embed"].fields) == 0
    assert len(message["embed"]) <= 6000
    assert message["file"].filename == "tv-calendar-2026-09.md"
    calendar_text = message["file"].fp.getvalue().decode("utf-8")
    assert all(episode["episode_name"] in calendar_text for episode in episodes)


@pytest.mark.asyncio
@pytest.mark.parametrize("slash_command", [False, True])
async def test_monthly_command_sends_large_calendar_in_one_message(slash_command):
    followup = SimpleNamespace(send=AsyncMock())
    ctx = SimpleNamespace(
        author=SimpleNamespace(id=123),
        interaction=SimpleNamespace(followup=followup) if slash_command else None,
        send=AsyncMock(),
        defer=AsyncMock(),
    )
    cog = TVShows.__new__(TVShows)
    cog._fetch_monthly_schedule = AsyncMock(return_value=_calendar_episodes(26, 1, 0))

    await cog.tv_monthly.callback(cog, ctx, month="2026-09")

    if slash_command:
        ctx.send.assert_not_awaited()
        followup.send.assert_awaited_once()
        reply = followup.send.await_args.kwargs
        assert reply["ephemeral"] is True
    else:
        followup.send.assert_not_awaited()
        ctx.send.assert_awaited_once()
        reply = ctx.send.await_args.kwargs
    assert reply["file"].filename == "tv-calendar-2026-09.md"


@pytest.mark.asyncio
async def test_fetch_monthly_schedule():
    mock_bot = MagicMock()
    mock_bot.loop = MagicMock()
    mock_bot.loop.run_in_executor = AsyncMock()

    mock_db = MagicMock()
    mock_db.get_user_tv_subscriptions.return_value = [
        {"show_tmdb_id": 125988, "show_name": "Silo", "show_tvmaze_id": 38052}
    ]

    cog = TVShows.__new__(TVShows)
    cog.bot = mock_bot
    cog.db_manager = mock_db

    # Setup run_in_executor to return subscriptions and episodes
    tvmaze_episodes = [
        {
            "id": 1,
            "name": "July Ep",
            "season": 3,
            "number": 5,
            "airdate": "2026-07-31",
        },
        {
            "id": 2,
            "name": "August Ep 1",
            "season": 3,
            "number": 6,
            "airdate": "2026-08-07",
        },
        {
            "id": 3,
            "name": "August Ep 2",
            "season": 3,
            "number": 7,
            "airdate": "2026-08-14",
        },
        {
            "id": 4,
            "name": "September Ep",
            "season": 3,
            "number": 10,
            "airdate": "2026-09-04",
        },
    ]

    async def side_effect(executor, func, *args):
        if func == mock_db.get_user_tv_subscriptions:
            return mock_db.get_user_tv_subscriptions(*args)
        return tvmaze_episodes

    mock_bot.loop.run_in_executor.side_effect = side_effect

    with patch("cogs.tv_shows.tvmaze_client.get_show_episodes", return_value=tvmaze_episodes):
        episodes = await cog._fetch_monthly_schedule(12345, 2026, 8)

    assert len(episodes) == 2
    assert episodes[0]["air_date"] == "2026-08-07"
    assert episodes[1]["air_date"] == "2026-08-14"
    assert episodes[0]["episode_name"] == "August Ep 1"


@pytest.mark.asyncio
@pytest.mark.parametrize("oversized_calendar", [False, True])
async def test_monthly_digest_schedule_conditions(db_manager, oversized_calendar):
    user_id = 123
    opted_out_user_id = 456
    assert db_manager.add_tv_show_subscription(user_id, 125988, "Silo", None, 38052)
    assert db_manager.add_tv_show_subscription(user_id, 108978, "Severance", None, 44933)
    assert db_manager.add_tv_show_subscription(opted_out_user_id, 125988, "Silo", None, 38052)
    assert db_manager.set_user_preference(user_id, "timezone", "Europe/Warsaw")
    assert db_manager.set_user_preference(user_id, "last_sent_tv_monthly_digest", "2026-08")
    assert db_manager.set_user_preference(opted_out_user_id, "tv_monthly_digest", False)

    user = SimpleNamespace(send=AsyncMock())
    cog = TVShows.__new__(TVShows)
    cog.bot = SimpleNamespace(loop=asyncio.get_running_loop(), get_user=MagicMock(return_value=user))
    cog.db_manager = db_manager
    episodes = _calendar_episodes(26, 1, 0) if oversized_calendar else []
    cog._fetch_monthly_schedule = AsyncMock(return_value=episodes)

    before_delivery = datetime(2026, 9, 1, 6, 59, tzinfo=timezone.utc)
    after_delivery = datetime(2026, 9, 1, 7, 15, tzinfo=timezone.utc)
    with patch("cogs.tv_shows.datetime", wraps=datetime) as mock_dt:
        mock_dt.now.return_value = before_delivery
        await cog.check_monthly_tv_digest()
        user.send.assert_not_awaited()

        mock_dt.now.return_value = after_delivery
        await cog.check_monthly_tv_digest()
        await cog.check_monthly_tv_digest()

    cog._fetch_monthly_schedule.assert_awaited_once_with(user_id, 2026, 9)
    cog.bot.get_user.assert_called_once_with(user_id)
    user.send.assert_awaited_once()
    message = user.send.await_args.kwargs
    assert "September 2026" in message["embed"].title
    if oversized_calendar:
        assert message["file"].filename == "tv-calendar-2026-09.md"
    else:
        assert "file" not in message
    assert db_manager.get_user_preference(user_id, "last_sent_tv_monthly_digest") == "2026-09"
    assert db_manager.get_user_preference(opted_out_user_id, "last_sent_tv_monthly_digest") is None


@pytest.mark.asyncio
async def test_tv_schedule_uses_tmdb_fallback_when_tvmaze_has_no_episode_in_window():
    today = date.today()
    soon_str = (today + timedelta(days=1)).isoformat()
    later_str = (today + timedelta(days=20)).isoformat()

    subs = [
        {"show_tmdb_id": 1, "show_name": "Hiatus Show", "show_tvmaze_id": 101},
        {"show_tmdb_id": 2, "show_name": "Later Show", "show_tvmaze_id": 102},
        {"show_tmdb_id": 3, "show_name": "Soon Show", "show_tvmaze_id": 103},
        {"show_tmdb_id": 4, "show_name": "No TVMaze Show", "show_tvmaze_id": None},
        {"show_tmdb_id": 5, "show_name": "Error Show", "show_tvmaze_id": 105},
    ]

    def fake_tvmaze_details(tvmaze_id, embed):
        if tvmaze_id == 101:
            return {"name": "Hiatus Show", "_embedded": {"nextepisode": None}}
        if tvmaze_id == 102:
            # TVMaze nextepisode is outside the 7-day window (e.g., Dexter-style date mismatch).
            return {"name": "Later Show", "_embedded": {"nextepisode": {"airdate": later_str, "season": 1, "number": 2, "name": "Far"}}}
        if tvmaze_id == 103:
            return {"name": "Soon Show", "_embedded": {"nextepisode": {"airdate": soon_str, "season": 1, "number": 1, "name": "Drop"}}}
        if tvmaze_id == 105:
            raise RuntimeError("TVMaze down")
        return None

    tmdb_calls = []

    def fake_tmdb_details(show_id):
        tmdb_calls.append(show_id)
        if show_id == 2:
            # TMDB has a broadcast date inside the 7-day window.
            return {"name": "Later Show", "next_episode_to_air": {"air_date": soon_str, "season_number": 2, "episode_number": 9, "name": "TMDB Date"}}
        if show_id == 4:
            return {"name": "No TVMaze Show", "next_episode_to_air": {"air_date": soon_str, "season_number": 2, "episode_number": 3, "name": "TMDB Ep"}}
        if show_id == 5:
            return {"name": "Error Show", "next_episode_to_air": {"air_date": soon_str, "season_number": 1, "episode_number": 4, "name": "Fallback Ep"}}
        return None

    mock_db = MagicMock()
    mock_db.get_user_tv_subscriptions.return_value = subs

    cog = TVShows.__new__(TVShows)
    cog.bot = SimpleNamespace(loop=asyncio.get_running_loop())
    cog.db_manager = mock_db
    cog.send_response = AsyncMock()

    ctx = SimpleNamespace(author=SimpleNamespace(id=123), defer=AsyncMock())

    with (
        patch("cogs.tv_shows.tvmaze_client.get_show_details", side_effect=fake_tvmaze_details),
        patch("cogs.tv_shows.tmdb_client.get_show_details", side_effect=fake_tmdb_details),
    ):
        await cog.tv_schedule.callback(cog, ctx, days=7)

    # Soon Show (id=3) was resolved by TVMaze so TMDB is skipped; all others fall back to TMDB.
    assert sorted(tmdb_calls) == [1, 2, 4, 5]
    cog.send_response.assert_awaited_once()
    embed = cog.send_response.await_args.kwargs["embed"]
    assert len(embed.fields) == 1
    field_text = embed.fields[0].value
    assert "Soon Show" in field_text
    assert "Later Show" in field_text
    assert "No TVMaze Show" in field_text
    assert "Error Show" in field_text
    assert "Hiatus Show" not in field_text


@pytest.mark.asyncio
async def test_fetch_monthly_schedule_uses_tmdb_fallback_when_tvmaze_has_no_episode_in_month():
    subs = [
        {"show_tmdb_id": 1, "show_name": "Other Month Show", "show_tvmaze_id": 201},
        {"show_tmdb_id": 2, "show_name": "Failing TVMaze Show", "show_tvmaze_id": 202},
        {"show_tmdb_id": 3, "show_name": "In Month Show", "show_tvmaze_id": 203},
    ]

    def fake_tvmaze_episodes(tvmaze_id):
        if tvmaze_id == 201:
            return [{"id": 1, "name": "July Ep", "season": 1, "number": 1, "airdate": "2026-07-15"}]
        if tvmaze_id == 203:
            return [{"id": 3, "name": "August TVMaze", "season": 1, "number": 3, "airdate": "2026-08-12"}]
        raise RuntimeError("TVMaze error")

    tmdb_calls = []

    def fake_tmdb_details(show_id):
        tmdb_calls.append(show_id)
        if show_id == 1:
            return {
                "name": "Other Month Show",
                "next_episode_to_air": {
                    "air_date": "2026-08-25",
                    "season_number": 1,
                    "episode_number": 2,
                    "name": "August TMDB Date",
                },
            }
        return {
            "name": "Failing TVMaze Show",
            "next_episode_to_air": {
                "air_date": "2026-08-20",
                "season_number": 1,
                "episode_number": 2,
                "name": "August Fallback",
            },
        }

    mock_db = MagicMock()
    mock_db.get_user_tv_subscriptions.return_value = subs

    cog = TVShows.__new__(TVShows)
    cog.bot = SimpleNamespace(loop=asyncio.get_running_loop())
    cog.db_manager = mock_db

    with (
        patch("cogs.tv_shows.tvmaze_client.get_show_episodes", side_effect=fake_tvmaze_episodes),
        patch("cogs.tv_shows.tmdb_client.get_show_details", side_effect=fake_tmdb_details),
    ):
        episodes = await cog._fetch_monthly_schedule(123, 2026, 8)

    # In Month Show (id=3) stays on TVMaze; shows 1 and 2 fall back to TMDB.
    assert sorted(tmdb_calls) == [1, 2]
    assert {ep["show_name"] for ep in episodes} == {"In Month Show", "Other Month Show", "Failing TVMaze Show"}
    sources = {ep["show_name"]: ep["source"] for ep in episodes}
    assert sources == {
        "In Month Show": "TVMaze",
        "Other Month Show": "TMDB",
        "Failing TVMaze Show": "TMDB",
    }


@pytest.mark.asyncio
async def test_tv_schedule_null_guards_same_day_previous_and_unnumbered():
    today_str = date.today().isoformat()

    subs = [
        {"show_tmdb_id": 1, "show_name": "Null Embedded Show", "show_tvmaze_id": 301},
        {"show_tmdb_id": 2, "show_name": "Same Day Show", "show_tvmaze_id": 302},
        {"show_tmdb_id": 3, "show_name": "Special Show", "show_tvmaze_id": 303},
    ]

    same_day_ep = {"id": 55, "airdate": today_str, "season": 2, "number": 4, "name": "Today Drop"}

    def fake_tvmaze_details(tvmaze_id, embed):
        if tvmaze_id == 301:
            return {"name": "Null Embedded Show", "_embedded": None}
        if tvmaze_id == 302:
            # Same-day previousepisode duplicated in nextepisode should appear once under Today.
            return {"name": "Same Day Show", "_embedded": {"previousepisode": same_day_ep, "nextepisode": same_day_ep}}
        if tvmaze_id == 303:
            return {
                "name": "Special Show",
                "_embedded": {"nextepisode": {"id": 77, "airdate": today_str, "season": 1, "number": None, "name": None}},
            }
        return None

    tmdb_calls = []

    def fake_tmdb_details(show_id):
        tmdb_calls.append(show_id)
        return {
            "name": "Null Embedded Show",
            "next_episode_to_air": {"air_date": today_str, "season_number": 1, "episode_number": 1, "name": "TMDB Rescue"},
        }

    mock_db = MagicMock()
    mock_db.get_user_tv_subscriptions.return_value = subs

    cog = TVShows.__new__(TVShows)
    cog.bot = SimpleNamespace(loop=asyncio.get_running_loop())
    cog.db_manager = mock_db
    cog.send_response = AsyncMock()
    ctx = SimpleNamespace(author=SimpleNamespace(id=123), defer=AsyncMock())

    with (
        patch("cogs.tv_shows.tvmaze_client.get_show_details", side_effect=fake_tvmaze_details),
        patch("cogs.tv_shows.tmdb_client.get_show_details", side_effect=fake_tmdb_details),
    ):
        await cog.tv_schedule.callback(cog, ctx, days=7)

    # Verify _embedded: null fell back to TMDB without touching healthy TVMaze shows.
    assert tmdb_calls == [1]
    embed = cog.send_response.await_args.kwargs["embed"]
    assert len(embed.fields) == 1
    field_text = embed.fields[0].value
    assert field_text.count("Same Day Show") == 1
    assert "Null Embedded Show" in field_text
    assert 'Special Show** - Unnumbered episode "TBA"' in field_text


@pytest.mark.asyncio
async def test_fetch_monthly_schedule_handles_null_rating_and_empty_list_fallback():
    subs = [
        {"show_tmdb_id": 1, "show_name": "Null Rating Show", "show_tvmaze_id": 401},
        {"show_tmdb_id": 2, "show_name": "Empty TVMaze Show", "show_tvmaze_id": 402},
    ]

    def fake_tvmaze_episodes(tvmaze_id):
        if tvmaze_id == 401:
            return [{"id": 1, "name": "No Rating Yet", "season": 1, "number": 1, "airdate": "2026-08-10", "rating": None}]
        return []

    tmdb_calls = []

    def fake_tmdb_details(show_id):
        tmdb_calls.append(show_id)
        return {
            "name": "Empty TVMaze Show",
            "next_episode_to_air": {"air_date": "2026-08-22", "season_number": 1, "episode_number": 2, "name": "TMDB Ep"},
        }

    mock_db = MagicMock()
    mock_db.get_user_tv_subscriptions.return_value = subs

    cog = TVShows.__new__(TVShows)
    cog.bot = SimpleNamespace(loop=asyncio.get_running_loop())
    cog.db_manager = mock_db

    with (
        patch("cogs.tv_shows.tvmaze_client.get_show_episodes", side_effect=fake_tvmaze_episodes),
        patch("cogs.tv_shows.tmdb_client.get_show_details", side_effect=fake_tmdb_details),
    ):
        episodes = await cog._fetch_monthly_schedule(123, 2026, 8)

    assert tmdb_calls == [2]
    assert {ep["show_name"] for ep in episodes} == {"Null Rating Show", "Empty TVMaze Show"}
    null_rating_ep = next(ep for ep in episodes if ep["show_name"] == "Null Rating Show")
    assert null_rating_ep["rating"] is None


@pytest.mark.asyncio
async def test_fetch_monthly_schedule_skips_malformed_items_and_normalizes_name():
    subs = [{"show_tmdb_id": 1, "show_name": "Mixed Show", "show_tvmaze_id": 501}]

    mixed_eps = [
        None,
        {"id": 2, "name": "Bad Date Type", "season": 1, "number": 1, "airdate": 12345},
        {"id": 3, "name": None, "season": 1, "number": 2, "airdate": "2026-08-15", "rating": None},
    ]

    mock_db = MagicMock()
    mock_db.get_user_tv_subscriptions.return_value = subs

    cog = TVShows.__new__(TVShows)
    cog.bot = SimpleNamespace(loop=asyncio.get_running_loop())
    cog.db_manager = mock_db

    with (
        patch("cogs.tv_shows.tvmaze_client.get_show_episodes", return_value=mixed_eps),
        patch("cogs.tv_shows.tmdb_client.get_show_details") as mock_tmdb,
    ):
        episodes = await cog._fetch_monthly_schedule(123, 2026, 8)

    mock_tmdb.assert_not_called()
    assert len(episodes) == 1
    assert episodes[0]["episode_number"] == 2
    assert episodes[0]["episode_name"] == "TBA"
