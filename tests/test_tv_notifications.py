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


def test_get_episode_release_dt_utc_handles_streaming_and_broadcast():
    # Blank airtime on a winter date -> 00:00 PST (08:00 UTC), overriding TVMaze's 12:00 UTC placeholder.
    winter_streaming = {
        "airdate": "2026-12-25",
        "airtime": "",
        "airstamp": "2026-12-25T12:00:00+00:00",
    }
    assert TVShows._get_episode_release_dt_utc(winter_streaming) == datetime(2026, 12, 25, 8, 0, tzinfo=timezone.utc)

    # Blank airtime on a summer date -> 00:00 PDT (07:00 UTC).
    summer_streaming = {
        "airdate": "2026-07-01",
        "airtime": "",
        "airstamp": "2026-07-01T12:00:00+00:00",
    }
    assert TVShows._get_episode_release_dt_utc(summer_streaming) == datetime(2026, 7, 1, 7, 0, tzinfo=timezone.utc)

    # Non-empty airtime (broadcast) -> keep TVMaze's exact airstamp.
    broadcast = {
        "airdate": "2026-08-09",
        "airtime": "21:00",
        "airstamp": "2026-08-10T01:00:00+00:00",
    }
    assert TVShows._get_episode_release_dt_utc(broadcast) == datetime(2026, 8, 10, 1, 0, tzinfo=timezone.utc)

    # Missing "airtime" key -> keep TVMaze's exact airstamp for backward compatibility.
    minimal = {
        "airdate": "2026-12-25",
        "airstamp": "2026-12-25T12:00:00+00:00",
    }
    assert TVShows._get_episode_release_dt_utc(minimal) == datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)

    # TBA episode with blank airtime and null/blank airstamp -> stays None (no fabricated time).
    for bad_airstamp in (None, "", "   "):
        tba = {
            "airdate": "2027-01-03",
            "airtime": "",
            "airstamp": bad_airstamp,
        }
        assert TVShows._get_episode_release_dt_utc(tba) is None


@pytest.mark.asyncio
async def test_streaming_premiere_notifies_at_pacific_midnight_and_catches_multi_episode_drop(db_manager, monkeypatch):
    import cogs.tv_shows as tv_shows_mod

    user_id = 777
    tmdb_id = 99999
    tvmaze_id = 68803
    assert db_manager.add_tv_show_subscription(user_id, tmdb_id, "Harry Potter", None, tvmaze_id)

    ep1 = {
        "id": 3581384,
        "season": 1,
        "number": 1,
        "name": "The Boy Who Lived",
        "airdate": "2026-12-25",
        "airtime": "",
        "airstamp": "2026-12-25T12:00:00+00:00",
    }
    ep2 = {
        "id": 3842044,
        "season": 1,
        "number": 2,
        "name": "The Sorting Hat",
        "airdate": "2026-12-25",
        "airtime": "",
        "airstamp": "2026-12-25T12:00:00+00:00",
    }

    current_now = datetime(2026, 12, 25, 7, 30, tzinfo=timezone.utc)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return current_now.replace(tzinfo=None)
            return current_now.astimezone(tz)

    monkeypatch.setattr(tv_shows_mod, "datetime", FrozenDateTime)
    monkeypatch.setattr(
        tvmaze_client,
        "get_show_details",
        lambda *_: {"name": "Harry Potter", "_embedded": {"previousepisode": None, "nextepisode": ep1}},
    )
    get_episodes = MagicMock(return_value=[ep1, ep2])
    monkeypatch.setattr(tvmaze_client, "get_show_episodes", get_episodes)

    user = SimpleNamespace(send=AsyncMock())
    cog = TVShows.__new__(TVShows)
    cog.bot = SimpleNamespace(loop=asyncio.get_running_loop(), fetch_user=AsyncMock(return_value=user))
    cog.db_manager = db_manager

    # 07:30 UTC (08:30 CET, before 00:00 PST): no DM yet.
    await cog.check_new_episodes()
    user.send.assert_not_awaited()

    # 08:15 UTC (09:15 CET, after 00:00 PST, before fake 12:00 UTC airstamp, previousepisode is None):
    # fetches full episode list and sends one combined DM with S01E01 and S01E02.
    current_now = datetime(2026, 12, 25, 8, 15, tzinfo=timezone.utc)
    await cog.check_new_episodes()
    get_episodes.assert_called_with(tvmaze_id)
    user.send.assert_awaited_once()
    embed = user.send.await_args.kwargs["embed"]
    assert "Harry Potter" in embed.title
    assert [field.name for field in embed.fields] == ["S01E01", "S01E02"]
    last_notified = db_manager.get_user_tv_subscriptions(user_id)[0]["last_notified_episode_details"]
    assert last_notified["season_number"] == 1
    assert last_notified["episode_number"] == 2

    # 12:15 UTC (after fake 12:00 UTC airstamp): no duplicate alerts.
    current_now = datetime(2026, 12, 25, 12, 15, tzinfo=timezone.utc)
    await cog.check_new_episodes()
    user.send.assert_awaited_once()
