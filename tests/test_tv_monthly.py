import asyncio
from datetime import datetime, date, timezone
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

    embed = TVShows._build_monthly_schedule_embed(2026, 8, episodes, "TestUser")
    assert "August 2026" in embed.title
    assert "**2** episode(s)" in embed.description
    assert len(embed.fields) == 2
    # Date headers
    assert any("Aug 26" in f.name for f in embed.fields)
    assert any("Aug 28" in f.name for f in embed.fields)


def test_build_monthly_schedule_embed_empty():
    embed = TVShows._build_monthly_schedule_embed(2026, 9, [], "TestUser")
    assert "September 2026" in embed.title
    assert "No new episodes scheduled" in embed.description
    assert len(embed.fields) == 0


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
async def test_monthly_digest_schedule_conditions(db_manager):
    user_id = 123
    opted_out_user_id = 456
    assert db_manager.add_tv_show_subscription(user_id, 125988, "Silo", None, 38052)
    assert db_manager.add_tv_show_subscription(user_id, 108978, "Severance", None, 44933)
    assert db_manager.add_tv_show_subscription(opted_out_user_id, 125988, "Silo", None, 38052)
    assert db_manager.set_user_preference(user_id, "timezone", "Europe/Warsaw")
    assert db_manager.set_user_preference(user_id, "last_sent_tv_monthly_digest", "2026-08")
    assert db_manager.set_user_preference(opted_out_user_id, "tv_monthly_digest", False)

    user = SimpleNamespace(display_name="Viewer", send=AsyncMock())
    cog = TVShows.__new__(TVShows)
    cog.bot = SimpleNamespace(loop=asyncio.get_running_loop(), get_user=MagicMock(return_value=user))
    cog.db_manager = db_manager
    cog._fetch_monthly_schedule = AsyncMock(return_value=[])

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
    assert "September 2026" in user.send.await_args.kwargs["embed"].title
    assert db_manager.get_user_preference(user_id, "last_sent_tv_monthly_digest") == "2026-09"
    assert db_manager.get_user_preference(opted_out_user_id, "last_sent_tv_monthly_digest") is None
