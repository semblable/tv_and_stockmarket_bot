import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from cogs.tv_shows import TVShows, tmdb_client, tvmaze_client


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["tvmaze", "tmdb"])
async def test_episode_alert_deduplication_is_scoped_to_the_show(db_manager, monkeypatch, provider):
    user_id = 999
    previous_show_id = 123
    new_show_id = 456
    previous_tvmaze_id = 101
    new_tvmaze_id = 102
    assert db_manager.add_tv_show_subscription(user_id, previous_show_id, "Previous Show", None, previous_tvmaze_id)
    assert db_manager.add_tv_show_subscription(user_id, new_show_id, "New Show", None, new_tvmaze_id)

    earlier_provider = "tmdb" if provider == "tvmaze" else "tvmaze"
    assert db_manager.add_sent_episode_notification(user_id, previous_show_id, f"{earlier_provider}:789", 2, 6)

    aired = datetime.now(timezone.utc) - timedelta(days=1)
    air_date = aired.date().isoformat()
    shows = {previous_show_id: "Previous Show", new_show_id: "New Show"}
    tvmaze_to_tmdb = {previous_tvmaze_id: previous_show_id, new_tvmaze_id: new_show_id}

    def tvmaze_episode(tvmaze_id):
        return {"id": tvmaze_id, "season": 2, "number": 6, "airdate": air_date, "airstamp": aired.isoformat()}

    def tvmaze_details(tvmaze_id, _embed):
        if provider == "tvmaze":
            return {
                "name": shows[tvmaze_to_tmdb[tvmaze_id]],
                "_embedded": {"previousepisode": tvmaze_episode(tvmaze_id)},
            }
        return None

    def tmdb_details(show_id):
        return {
            "name": shows[show_id],
            "last_episode_to_air": {"id": show_id, "season_number": 2, "episode_number": 6, "air_date": air_date},
        }

    monkeypatch.setattr(tvmaze_client, "get_show_details", tvmaze_details)
    monkeypatch.setattr(tvmaze_client, "get_show_episodes", lambda tvmaze_id: [tvmaze_episode(tvmaze_id)])
    monkeypatch.setattr(tmdb_client, "get_show_details", tmdb_details)

    user = SimpleNamespace(send=AsyncMock())
    cog = TVShows.__new__(TVShows)
    cog.bot = SimpleNamespace(loop=asyncio.get_running_loop(), fetch_user=AsyncMock(return_value=user))
    cog.db_manager = db_manager

    await cog.check_new_episodes()

    user.send.assert_awaited_once()
    embed = user.send.await_args.kwargs["embed"]
    assert embed.title.endswith("New Show")
    assert "S02E06" in embed.description
    notification_id = new_tvmaze_id if provider == "tvmaze" else new_show_id
    assert db_manager.has_user_been_notified_for_episode(user_id, new_show_id, f"{provider}:{notification_id}")

    await cog.check_new_episodes()

    user.send.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("episode_numbers", [(6,), (None,), (None, 6)])
async def test_episode_alert_retries_failed_dm(db_manager, monkeypatch, episode_numbers):
    user_id = 123
    tmdb_id = 456
    tvmaze_id = 789
    assert db_manager.add_tv_show_subscription(user_id, tmdb_id, "New Show", None, tvmaze_id)
    aired = datetime.now(timezone.utc) - timedelta(days=1)
    episodes = [
        {
            "id": 100 + index,
            "season": 2,
            "number": number,
            "name": "Behind the Scenes" if number is None else "Episode Six",
            "airdate": aired.date().isoformat(),
            "airstamp": aired.isoformat(),
        }
        for index, number in enumerate(episode_numbers)
    ]

    monkeypatch.setattr(tvmaze_client, "get_show_details", lambda *_: {"_embedded": {"previousepisode": episodes[-1]}})
    monkeypatch.setattr(tvmaze_client, "get_show_episodes", lambda _: episodes)

    user = SimpleNamespace(send=AsyncMock(side_effect=discord.HTTPException(MagicMock(status=503), "Unavailable")))
    cog = TVShows.__new__(TVShows)
    cog.bot = SimpleNamespace(loop=asyncio.get_running_loop(), fetch_user=AsyncMock(return_value=user))
    cog.db_manager = db_manager

    await cog.check_new_episodes()

    user.send.assert_awaited_once()
    assert db_manager.get_user_tv_subscriptions(user_id)[0]["last_notified_episode_details"] is None
    for ep in episodes:
        assert not db_manager.has_user_been_notified_for_episode(user_id, tmdb_id, f"tvmaze:{ep['id']}")

    user.send.side_effect = None
    await cog.check_new_episodes()

    assert user.send.await_count == 2
    embed = user.send.await_args.kwargs["embed"]
    if len(episodes) == 2:
        assert [field.name for field in embed.fields] == ["Unnumbered episode", "S02E06"]
    elif episode_numbers[0] is None:
        assert 'Unnumbered episode - "Behind the Scenes"' in embed.description
    else:
        assert 'S02E06 - "Episode Six"' in embed.description
    assert db_manager.get_user_tv_subscriptions(user_id)[0]["last_notified_episode_details"] is not None
    for ep in episodes:
        assert db_manager.has_user_been_notified_for_episode(user_id, tmdb_id, f"tvmaze:{ep['id']}")

    await cog.check_new_episodes()

    assert user.send.await_count == 2
