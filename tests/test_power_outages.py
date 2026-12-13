from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import requests

from api_clients import tauron_outages_client
from cogs.power_outages import PowerOutagesCog


def _make_raw_item(
    outage_id="outage-1",
    type_id=1,
    start_iso="2026-12-15T06:00:00Z",
    end_iso="2026-12-15T14:00:00Z",
    message="Katowice: Śląska nr 39, Bronisławy nr 29.",
    is_active=True,
    center=None,
):
    return {
        "OutageId": outage_id,
        "TypeId": type_id,
        "StartDate": start_iso,
        "EndDate": end_iso,
        "Modified": "2026-12-13T10:00:00Z",
        "Message": message,
        "IsActive": is_active,
        "Center": center if center is not None else {"lat": 50.25, "lng": 19.02},
    }


def test_normalize_polish_text_and_street_key():
    assert tauron_outages_client.normalize_polish_text("Żółć ŚlĄska Łąka") == "zolc slaska laka"
    assert tauron_outages_client.normalize_street_key(None) == "*"
    assert tauron_outages_client.normalize_street_key("") == "*"
    assert tauron_outages_client.normalize_street_key("All") == "*"
    assert tauron_outages_client.normalize_street_key("Całe Katowice") == "*"
    assert tauron_outages_client.normalize_street_key("ul. Śląska") == "slaska"
    assert tauron_outages_client.normalize_street_key("Al. Korfantego") == "korfantego"
    assert tauron_outages_client.normalize_street_key("os. Tysiąclecia") == "tysiaclecia"
    assert tauron_outages_client.normalize_street_key("pl. Wolności") == "wolnosci"


def test_matches_street_diacritics_word_boundary_and_multicity():
    msg = "Katowice: Śląska nr 39, 41, Warmińska nr 10."
    assert tauron_outages_client.matches_street(msg, "*") is True
    assert tauron_outages_client.matches_street(msg, "slaska") is True
    assert tauron_outages_client.matches_street(msg, "warminska") is True

    podlaska_msg = "Katowice: Podlaska nr 1, 2."
    assert tauron_outages_client.matches_street(podlaska_msg, "slaska") is False

    multicity_msg = (
        "Goczałkowice-Zdrój: Śląska nr 1, Zimowa nr 2.\r\n"
        "Katowice: Morawa nr 21, Bednarska nr 35.\r\n"
        "Pszczyna: Bielska nr 10."
    )
    assert tauron_outages_client.matches_street(multicity_msg, "slaska") is False
    assert tauron_outages_client.matches_street(multicity_msg, "morawa") is True

    qualified_msg = "Katowice - Ligota: ul. Panewnicka nr 10."
    assert tauron_outages_client.is_katowice_outage({"Message": qualified_msg}) is True
    assert tauron_outages_client.matches_street(qualified_msg, "panewnicka") is True


def test_content_hash_ignores_other_cities_in_multicity_outage():
    now_utc = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    item_v1 = _make_raw_item(
        outage_id="multi-1",
        message="Goczałkowice-Zdrój: Zimowa 1.\r\nKatowice: Morawa 21.",
    )
    item_v2 = _make_raw_item(
        outage_id="multi-1",
        message="Goczałkowice-Zdrój: Zimowa 1, Podlaska 2.\r\nKatowice: Morawa 21.",
    )
    with patch("api_clients.tauron_outages_client.resilient_get") as mock_get:
        mock_get.return_value = MagicMock(status_code=200)
        mock_get.return_value.json.return_value = {"OutageItems": [item_v1]}
        out1 = tauron_outages_client.get_katowice_outages(now_utc=now_utc)
        mock_get.return_value.json.return_value = {"OutageItems": [item_v2]}
        out2 = tauron_outages_client.get_katowice_outages(now_utc=now_utc)

    assert out1 is not None and out2 is not None
    assert out1[0]["content_hash"] == out2[0]["content_hash"]


def test_get_katowice_outages_filters_and_handles_errors():
    now_utc = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    payload = {
        "OutageItems": [
            # Regional leak with another city -> excluded
            _make_raw_item(
                outage_id="leak-1",
                type_id=2,
                start_iso="2026-12-13T11:00:00Z",
                end_iso="2026-12-13T15:00:00Z",
                message="Goczałkowice-Zdrój: Zimowa, Podlaska.\r\nPszczyna: Bielska;",
                center={"lat": 49.95, "lng": 18.95},
            ),
            # Inactive -> excluded
            _make_raw_item(
                outage_id="inactive-1",
                is_active=False,
                message="Katowice: Morawa nr 5.",
            ),
            # Expired -> excluded
            _make_raw_item(
                outage_id="expired-1",
                start_iso="2026-12-13T08:00:00Z",
                end_iso="2026-12-13T10:00:00Z",
                message="Katowice: Morawa nr 6.",
            ),
            # Planned Katowice -> kept
            _make_raw_item(
                outage_id="planned-1",
                type_id=1,
                start_iso="2026-12-15T06:00:00Z",
                end_iso="2026-12-15T14:00:00Z",
                message="Katowice: Śląska nr 39.",
            ),
            # Emergency without city prefix, inside Katowice bounding box -> kept & sorted first
            _make_raw_item(
                outage_id="awaria-1",
                type_id=2,
                start_iso="2026-12-13T11:30:00Z",
                end_iso="2026-12-13T16:00:00Z",
                message="Awaria w rejonie stacji trafo Ligota.",
                center={"lat": 50.22, "lng": 18.98},
            ),
            # Emergency without city prefix, outside Katowice bounding box -> excluded
            _make_raw_item(
                outage_id="awaria-outside",
                type_id=2,
                start_iso="2026-12-13T11:30:00Z",
                end_iso="2026-12-13T16:00:00Z",
                message="Awaria w rejonie stacji trafo Tychy.",
                center={"lat": 50.11, "lng": 18.98},
            ),
        ]
    }

    with patch("api_clients.tauron_outages_client.resilient_get") as mock_get:
        mock_get.return_value = MagicMock(status_code=200)
        mock_get.return_value.json.return_value = payload
        outages = tauron_outages_client.get_katowice_outages(now_utc=now_utc)

    assert outages is not None
    assert [o["outage_id"] for o in outages] == ["awaria-1", "planned-1"]
    assert outages[0]["is_unplanned"] is True
    assert outages[1]["is_planned"] is True

    with patch(
        "api_clients.tauron_outages_client.resilient_get",
        side_effect=requests.exceptions.Timeout("timeout"),
    ):
        assert tauron_outages_client.get_katowice_outages(now_utc=now_utc) is None

    with patch("api_clients.tauron_outages_client.resilient_get") as mock_get:
        mock_get.return_value = MagicMock(status_code=503)
        assert tauron_outages_client.get_katowice_outages(now_utc=now_utc) is None


def test_search_katowice_streets():
    assert tauron_outages_client.search_katowice_streets("Sl") == []

    sample = [
        {"Name": "Śląska", "FullName": "ul. Śląska", "GAID": 100},
        {"Name": "Śląska", "FullName": "ul. Śląska", "GAID": 100},
        {"Name": "Śląskich Powstańców", "FullName": "pl. Śląskich Powstańców", "GAID": 101},
    ]
    with patch("api_clients.tauron_outages_client.requests.get") as mock_get:
        mock_get.return_value = MagicMock(status_code=200)
        mock_get.return_value.json.return_value = sample
        results = tauron_outages_client.search_katowice_streets("Ślą")

    assert len(results) == 2
    assert results[0] == {"name": "Śląska", "full_name": "ul. Śląska", "gaid": 100}
    assert results[1]["name"] == "Śląskich Powstańców"


def test_power_outages_db_mixin(db_manager):
    uid = 42
    assert db_manager.add_power_outage_subscription(uid, "ul. Śląska", "slaska", lead_minutes=60)
    assert db_manager.add_power_outage_subscription(uid, "Śląska", "slaska", lead_minutes=90)
    assert db_manager.add_power_outage_subscription(uid, "All Katowice", "*", lead_minutes=30)

    subs = db_manager.get_user_power_outage_subscriptions(uid)
    assert len(subs) == 2
    assert subs[0]["street_key"] == "*"
    assert subs[1]["street_key"] == "slaska"
    assert subs[1]["street_query"] == "Śląska"
    assert subs[1]["lead_minutes"] == 90

    assert db_manager.upsert_power_outage_notification_state(
        uid, "out-1", "hash-1", None, "2026-12-10 10:00:00"
    )
    assert db_manager.upsert_power_outage_notification_state(
        uid, "out-2", "hash-2", "2026-12-20T06:00:00Z", "2026-12-20 14:00:00"
    )
    assert db_manager.upsert_power_outage_notification_state(
        uid, "out-null-old", "hash-old", None, None
    )
    db_manager._execute_query(
        "UPDATE power_outage_notifications SET updated_at = '2026-12-01 00:00:00' WHERE outage_id = 'out-null-old'",
        commit=True,
    )
    state = db_manager.get_power_outage_notification_state(uid, "out-1")
    assert state is not None
    assert state["content_hash"] == "hash-1"

    assert db_manager.prune_expired_power_outage_notifications("2026-12-12 00:00:00")
    assert db_manager.get_power_outage_notification_state(uid, "out-1") is None
    assert db_manager.get_power_outage_notification_state(uid, "out-null-old") is None
    assert db_manager.get_power_outage_notification_state(uid, "out-2") is not None

    # Removing non-existent returns False
    assert db_manager.remove_power_outage_subscription(uid, "nonexistent") is False
    # Removing one leaves notification state intact
    assert db_manager.remove_power_outage_subscription(uid, "*") is True
    assert db_manager.get_power_outage_notification_state(uid, "out-2") is not None
    # Removing last subscription cleans up user's notification records
    assert db_manager.remove_power_outage_subscription(uid, "slaska") is True
    assert db_manager.get_power_outage_notification_state(uid, "out-2") is None

    # Clear helper
    db_manager.add_power_outage_subscription(uid, "Morawa", "morawa", lead_minutes=60)
    db_manager.upsert_power_outage_notification_state(uid, "out-3", "hash-3", None, None)
    assert db_manager.clear_power_outage_subscriptions(uid) == 1
    assert db_manager.get_user_power_outage_subscriptions(uid) == []
    assert db_manager.get_power_outage_notification_state(uid, "out-3") is None


def _build_outage(
    outage_id="out-1",
    type_id=1,
    start_dt=datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc),
    end_dt=datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc),
    message="Katowice: Śląska nr 39, Bronisławy nr 29.",
):
    start_iso = start_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    end_iso = end_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "outage_id": outage_id,
        "type_id": type_id,
        "is_planned": type_id == 1,
        "is_unplanned": type_id == 2,
        "start_dt": start_dt,
        "end_dt": end_dt,
        "start_iso": start_iso,
        "end_iso": end_iso,
        "modified_iso": "2026-12-13T10:00:00Z",
        "message": message,
        "katowice_message": message,
        "content_hash": tauron_outages_client.compute_outage_hash(type_id, start_iso, end_iso, message),
    }


async def test_no_http_calls_when_no_subscribers(db_manager, mock_bot):
    cog = PowerOutagesCog(mock_bot, db_manager)
    with patch("api_clients.tauron_outages_client.get_katowice_outages") as fetch:
        await cog.check_power_outages()
    fetch.assert_not_called()


async def test_deduplication_update_and_prestart_reminder_lifecycle(db_manager, mock_bot):
    uid = 101
    db_manager.add_power_outage_subscription(uid, "Śląska", "slaska", lead_minutes=60)
    db_manager.add_power_outage_subscription(uid, "Bronisławy", "bronislawy", lead_minutes=60)
    send_dm = mock_bot.get_user.return_value.send = AsyncMock()

    cog = PowerOutagesCog(mock_bot, db_manager)

    t0 = datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc)
    outage_v1 = _build_outage(
        outage_id="out-lifecycle",
        type_id=1,
        start_dt=datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc),
        end_dt=datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc),
    )

    # 1) First discovery -> 1 DM (even though both subscribed streets matched)
    with (
        patch("cogs.power_outages.utc_now", return_value=t0),
        patch("api_clients.tauron_outages_client.get_katowice_outages", return_value=[outage_v1]),
    ):
        await cog.check_power_outages()
    assert send_dm.await_count == 1
    embed1 = send_dm.await_args.kwargs["embed"]
    assert "Planned Power Outage" in embed1.title
    matched_field = next(f for f in embed1.fields if f.name == "Matched filter")
    assert "Śląska" in matched_field.value and "Bronisławy" in matched_field.value

    # 2) Identical poll outside reminder window -> no DM
    t1 = datetime(2026, 12, 15, 4, 30, tzinfo=timezone.utc)
    with (
        patch("cogs.power_outages.utc_now", return_value=t1),
        patch("api_clients.tauron_outages_client.get_katowice_outages", return_value=[outage_v1]),
    ):
        await cog.check_power_outages()
    assert send_dm.await_count == 1

    # 3) Rescheduled further into the future -> Update DM + re-arm reminder
    outage_v2 = _build_outage(
        outage_id="out-lifecycle",
        type_id=1,
        start_dt=datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc),
        end_dt=datetime(2026, 12, 15, 16, 0, tzinfo=timezone.utc),
    )
    t2 = datetime(2026, 12, 15, 5, 30, tzinfo=timezone.utc)
    with (
        patch("cogs.power_outages.utc_now", return_value=t2),
        patch("api_clients.tauron_outages_client.get_katowice_outages", return_value=[outage_v2]),
    ):
        await cog.check_power_outages()
    assert send_dm.await_count == 2
    assert "Updated" in send_dm.await_args.kwargs["embed"].title

    # 4) Inside lead_minutes (60 min before 08:00) -> Pre-start reminder DM
    t3 = datetime(2026, 12, 15, 7, 15, tzinfo=timezone.utc)
    with (
        patch("cogs.power_outages.utc_now", return_value=t3),
        patch("api_clients.tauron_outages_client.get_katowice_outages", return_value=[outage_v2]),
    ):
        await cog.check_power_outages()
    assert send_dm.await_count == 3
    assert "Starting Soon" in send_dm.await_args.kwargs["embed"].title

    # 5) Next poll still before start -> no duplicate reminder
    t4 = datetime(2026, 12, 15, 7, 25, tzinfo=timezone.utc)
    with (
        patch("cogs.power_outages.utc_now", return_value=t4),
        patch("api_clients.tauron_outages_client.get_katowice_outages", return_value=[outage_v2]),
    ):
        await cog.check_power_outages()
    assert send_dm.await_count == 3


async def test_brand_new_outage_inside_lead_window_sends_only_one_alert(db_manager, mock_bot):
    uid = 202
    db_manager.add_power_outage_subscription(uid, "Morawa", "morawa", lead_minutes=60)
    send_dm = mock_bot.get_user.return_value.send = AsyncMock()
    cog = PowerOutagesCog(mock_bot, db_manager)

    outage = _build_outage(
        outage_id="out-imminent",
        type_id=1,
        start_dt=datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc),
        end_dt=datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc),
        message="Katowice: Morawa nr 21.",
    )
    t_inside = datetime(2026, 12, 15, 7, 30, tzinfo=timezone.utc)
    t_next = datetime(2026, 12, 15, 7, 40, tzinfo=timezone.utc)

    with (
        patch("cogs.power_outages.utc_now", return_value=t_inside),
        patch("api_clients.tauron_outages_client.get_katowice_outages", return_value=[outage]),
    ):
        await cog.check_power_outages()
    assert send_dm.await_count == 1

    with (
        patch("cogs.power_outages.utc_now", return_value=t_next),
        patch("api_clients.tauron_outages_client.get_katowice_outages", return_value=[outage]),
    ):
        await cog.check_power_outages()
    assert send_dm.await_count == 1


async def test_dnd_defers_planned_outage_but_delivers_unplanned_awaria(db_manager, mock_bot):
    uid = 303
    db_manager.add_power_outage_subscription(uid, "All Katowice", "*", lead_minutes=60)
    db_manager.set_user_preference(uid, "timezone", "Europe/Warsaw")
    db_manager.set_user_preference(uid, "dnd_enabled", True)
    db_manager.set_user_preference(uid, "dnd_start_time", "22:00")
    db_manager.set_user_preference(uid, "dnd_end_time", "07:00")

    send_dm = mock_bot.get_user.return_value.send = AsyncMock()
    cog = PowerOutagesCog(mock_bot, db_manager)

    planned = _build_outage(
        outage_id="planned-dnd",
        type_id=1,
        start_dt=datetime(2026, 12, 16, 8, 0, tzinfo=timezone.utc),
        end_dt=datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc),
        message="Katowice: Techników nr 9.",
    )
    awaria = _build_outage(
        outage_id="awaria-dnd",
        type_id=2,
        start_dt=datetime(2026, 12, 15, 22, 10, tzinfo=timezone.utc),
        end_dt=datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc),
        message="Katowice: Brynicy nr 2.",
    )

    # 23:30 Warsaw time (22:30 UTC) -> inside DND
    t_dnd = datetime(2026, 12, 15, 22, 30, tzinfo=timezone.utc)
    with (
        patch("cogs.power_outages.utc_now", return_value=t_dnd),
        patch("api_clients.tauron_outages_client.get_katowice_outages", return_value=[awaria, planned]),
    ):
        await cog.check_power_outages()

    assert send_dm.await_count == 1
    assert "Awaria" in send_dm.await_args.kwargs["embed"].title

    # 08:00 Warsaw time (07:00 UTC) -> outside DND -> deferred planned outage now sent
    t_morning = datetime(2026, 12, 16, 7, 0, tzinfo=timezone.utc)
    with (
        patch("cogs.power_outages.utc_now", return_value=t_morning),
        patch("api_clients.tauron_outages_client.get_katowice_outages", return_value=[awaria, planned]),
    ):
        await cog.check_power_outages()

    assert send_dm.await_count == 2
    assert "Planned Power Outage" in send_dm.await_args.kwargs["embed"].title


async def test_cog_load_dm_patch_and_subscribe_seeds_existing_outages(db_manager, mock_bot):
    cog = PowerOutagesCog(mock_bot, db_manager)
    with patch("discord.ext.tasks.Loop.start") as loop_start:
        await cog.cog_load()
    loop_start.assert_called_once()

    app_group = cog.power.app_command
    assert app_group is not None
    assert app_group.allowed_contexts.dm_channel is True
    assert app_group.allowed_contexts.private_channel is True
    assert app_group.allowed_installs.user is True
    for child in app_group.walk_commands():
        assert child.allowed_contexts.dm_channel is True
        assert child.allowed_contexts.private_channel is True
        assert child.allowed_installs.user is True

    existing = _build_outage(
        outage_id="existing-1",
        type_id=1,
        start_dt=datetime(2026, 12, 16, 8, 0, tzinfo=timezone.utc),
        end_dt=datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc),
        message="Katowice: Śląska nr 39.",
    )
    ctx = MagicMock()
    ctx.author = SimpleNamespace(id=505)
    ctx.guild = None
    ctx.interaction = None
    ctx.send = AsyncMock()

    now_utc = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
    with (
        patch("cogs.power_outages.utc_now", return_value=now_utc),
        patch("api_clients.tauron_outages_client.get_katowice_outages", return_value=[existing]),
    ):
        await cog.power_subscribe.callback(cog, ctx, street="ul. Śląska", lead_minutes=60)

    ctx.send.assert_awaited_once()
    embed = ctx.send.await_args.kwargs["embed"]
    assert "Power Outage Alerts Enabled" in embed.title
    assert any("Currently Matching Outages (1)" in f.name for f in embed.fields)

    state = db_manager.get_power_outage_notification_state(505, "existing-1")
    assert state is not None
    assert state["reminded_start_at"] is None


async def test_deliver_dm_forbidden_skips_state_and_remaining_outages(db_manager, mock_bot):
    uid = 606
    db_manager.add_power_outage_subscription(uid, "All Katowice", "*", lead_minutes=60)
    mock_bot.get_user.return_value.send = AsyncMock(
        side_effect=discord.Forbidden(MagicMock(status=403), "Cannot send messages to this user")
    )
    cog = PowerOutagesCog(mock_bot, db_manager)
    outages = [_build_outage(outage_id="f-1"), _build_outage(outage_id="f-2")]

    with patch("api_clients.tauron_outages_client.get_katowice_outages", return_value=outages):
        await cog.check_power_outages()

    # Stops after first Forbidden in the cycle; does not persist state
    assert mock_bot.get_user.return_value.send.await_count == 1
    assert db_manager.get_power_outage_notification_state(uid, "f-1") is None
    assert db_manager.get_power_outage_notification_state(uid, "f-2") is None


async def test_autocomplete_and_commands_check_unsubscribe_list_validation(db_manager, mock_bot):
    uid = 707
    cog = PowerOutagesCog(mock_bot, db_manager)
    db_manager.add_power_outage_subscription(uid, "All Katowice", "*", lead_minutes=60)
    db_manager.add_power_outage_subscription(uid, "ul. Śląska", "slaska", lead_minutes=30)

    interaction = SimpleNamespace(user=SimpleNamespace(id=uid))

    # Subscribed autocomplete: '*' emits '*' (NOT 'all'), and 'slas' matches 'ul. Śląska'
    all_choices = await cog._subscribed_street_autocomplete(interaction, "")
    assert ("All Katowice", "*") in [(c.name, c.value) for c in all_choices]
    assert ("All subscriptions (clear all)", "all") in [(c.name, c.value) for c in all_choices]

    filtered_choices = await cog._subscribed_street_autocomplete(interaction, "slas")
    assert [c.value for c in filtered_choices] == ["ul. Śląska"]

    # Katowice street autocomplete
    with patch(
        "api_clients.tauron_outages_client.search_katowice_streets",
        return_value=[{"name": "Śląska", "full_name": "ul. Śląska", "gaid": 1}],
    ):
        street_choices = await cog._katowice_street_autocomplete(interaction, "Ślą")
    assert [(c.name, c.value) for c in street_choices] == [("ul. Śląska", "Śląska")]

    def _ctx():
        c = MagicMock()
        c.author = SimpleNamespace(id=uid)
        c.guild = None
        c.interaction = None
        c.send = AsyncMock()
        return c

    # Unsubscribe '*' removes only All Katowice, preserving ul. Śląska
    ctx = _ctx()
    await cog.power_unsubscribe.callback(cog, ctx, street="*")
    assert "All Katowice" in ctx.send.await_args.kwargs["content"]
    assert [s["street_key"] for s in db_manager.get_user_power_outage_subscriptions(uid)] == ["slaska"]

    # List command
    ctx = _ctx()
    await cog.power_list.callback(cog, ctx)
    assert "ul. Śląska" in ctx.send.await_args.kwargs["embed"].description

    # Unsubscribe 'all' clears everything
    ctx = _ctx()
    await cog.power_unsubscribe.callback(cog, ctx, street="all")
    assert "Removed all" in ctx.send.await_args.kwargs["content"]
    assert db_manager.get_user_power_outage_subscriptions(uid) == []

    # Subscribe validation errors
    ctx = _ctx()
    await cog.power_subscribe.callback(cog, ctx, street="Śląska", lead_minutes=-5)
    assert "lead_minutes" in ctx.send.await_args.kwargs["content"]

    ctx = _ctx()
    await cog.power_subscribe.callback(cog, ctx, street="a", lead_minutes=60)
    assert "at least 2 characters" in ctx.send.await_args.kwargs["content"]

    # power_check: long street title clamped <= 256, >10 outages, and API error
    many = [_build_outage(outage_id=f"o-{i}") for i in range(12)]
    ctx = _ctx()
    with patch("api_clients.tauron_outages_client.get_katowice_outages", return_value=many):
        await cog.power_check.callback(cog, ctx, street="X" * 300)
    err_or_empty = ctx.send.await_args.kwargs["embed"]
    assert len(err_or_empty.title) <= 256
    assert "No active or planned" in err_or_empty.description

    ctx = _ctx()
    with patch("api_clients.tauron_outages_client.get_katowice_outages", return_value=many):
        await cog.power_check.callback(cog, ctx, street=None)
    desc = ctx.send.await_args.kwargs["embed"].description
    assert "and 2 more outage(s)" in desc

    ctx = _ctx()
    with patch("api_clients.tauron_outages_client.get_katowice_outages", return_value=None):
        await cog.power_check.callback(cog, ctx, street=None)
    assert "Could not fetch outage data" in ctx.send.await_args.kwargs["content"]


def test_normalize_and_split_house_number():
    assert tauron_outages_client.normalize_house_number(None) == ""
    assert tauron_outages_client.normalize_house_number("   ") == ""
    assert tauron_outages_client.normalize_house_number("229a") == "229a"
    assert tauron_outages_client.normalize_house_number("229 A") == "229a"
    assert tauron_outages_client.normalize_house_number("nr 229A") == "229a"
    assert tauron_outages_client.normalize_house_number("abc") is None
    assert tauron_outages_client.normalize_house_number("12ab") is None

    assert tauron_outages_client.split_street_and_house_number("Armii Krajowej 229a") == (
        "Armii Krajowej",
        "229a",
    )
    assert tauron_outages_client.split_street_and_house_number("ul. Armii Krajowej nr 229 A") == (
        "ul. Armii Krajowej",
        "229 A",
    )
    assert tauron_outages_client.split_street_and_house_number("ul. 3 Maja") == ("ul. 3 Maja", None)
    assert tauron_outages_client.split_street_and_house_number("os. 1000-lecia") == (
        "os. 1000-lecia",
        None,
    )
    assert tauron_outages_client.split_street_and_house_number("ul. 73 Pułku Piechoty") == (
        "ul. 73 Pułku Piechoty",
        None,
    )
    assert tauron_outages_client.split_street_and_house_number("Armii Krajowej 10", "229a") == (
        "Armii Krajowej 10",
        "229a",
    )


def test_matches_street_with_house_number_parsing():
    # Single + lettered + continuation letters
    msg1 = "Katowice: Szczecińska nr 18, 18 A, B, C, garaże."
    for hn in ("18", "18a", "18b", "18c"):
        assert tauron_outages_client.matches_street(msg1, "szczecinska", hn) is True
    for hn in ("18d", "19"):
        assert tauron_outages_client.matches_street(msg1, "szczecinska", hn) is False

    # Exact number without lettered variants -> matches plain and lettered
    msg2 = "Katowice: Armii Krajowej nr 225, 229."
    assert tauron_outages_client.matches_street(msg2, "armii krajowej", "229") is True
    assert tauron_outages_client.matches_street(msg2, "armii krajowej", "229a") is True
    assert tauron_outages_client.matches_street(msg2, "armii krajowej", "227") is False

    # Ranges ('od X do Y' and 'X - Y')
    msg3 = "Katowice: Morawa od 21 do 47 A i od 22 do 42, Jankego nr 42 - 55."
    for hn in ("25", "25a", "47a"):
        assert tauron_outages_client.matches_street(msg3, "morawa", hn) is True
    for hn in ("19", "47b", "48"):
        assert tauron_outages_client.matches_street(msg3, "morawa", hn) is False
    assert tauron_outages_client.matches_street(msg3, "jankego", "50") is True
    assert tauron_outages_client.matches_street(msg3, "jankego", "56") is False

    # Lettered same-number range
    msg4 = "Katowice: Armii Krajowej nr 229a-229c."
    assert tauron_outages_client.matches_street(msg4, "armii krajowej", "229b") is True
    assert tauron_outages_client.matches_street(msg4, "armii krajowej", "229d") is False

    # Multi-street isolation
    msg5 = "Katowice: Armii Krajowej nr 10, 12, Panewnicka nr 229a."
    assert tauron_outages_client.matches_street(msg5, "armii krajowej", "229a") is False
    assert tauron_outages_client.matches_street(msg5, "panewnicka", "229a") is True

    # Safe fallback when no house numbers are listed for that street
    msg6 = "Katowice: Armii Krajowej, Panewnicka nr 10."
    assert tauron_outages_client.matches_street(msg6, "armii krajowej", "229a") is True
    msg7 = "Katowice: Armii Krajowej garaże."
    assert tauron_outages_client.matches_street(msg7, "armii krajowej", "229a") is True

    # Conjunction 'i' is not mistaken for house suffix letter 'i'
    msg8 = "Katowice: Armii Krajowej nr 18, 18 A i 20."
    assert tauron_outages_client.matches_street(msg8, "armii krajowej", "18") is True
    assert tauron_outages_client.matches_street(msg8, "armii krajowej", "18a") is True
    assert tauron_outages_client.matches_street(msg8, "armii krajowej", "20") is True
    assert tauron_outages_client.matches_street(msg8, "armii krajowej", "18i") is False


def test_db_migration_and_multiple_house_numbers(tmp_path):
    import sqlite3
    from data_manager import DataManager

    db_path = str(tmp_path / "legacy_power.db")
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE power_outage_subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            city TEXT NOT NULL DEFAULT 'Katowice',
            street_query TEXT NOT NULL DEFAULT '',
            street_key TEXT NOT NULL DEFAULT '*',
            lead_minutes INTEGER NOT NULL DEFAULT 60,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_id, city, street_key)
        )
        """
    )
    conn.execute(
        """
        INSERT INTO power_outage_subscriptions (user_id, city, street_query, street_key, lead_minutes)
        VALUES ('111', 'Katowice', 'ul. Śląska', 'slaska', 45)
        """
    )
    conn.commit()
    conn.close()

    with patch("data_manager.SQLITE_DB_PATH", db_path):
        mgr = DataManager()
        try:
            subs = mgr.get_user_power_outage_subscriptions(111)
            assert len(subs) == 1
            assert subs[0]["street_key"] == "slaska"
            assert subs[0]["house_number"] == ""
            assert subs[0]["lead_minutes"] == 45

            assert mgr.add_power_outage_subscription(
                222, "Armii Krajowej", "armii krajowej", lead_minutes=60, house_number="229a"
            )
            assert mgr.add_power_outage_subscription(
                222, "Armii Krajowej", "armii krajowej", lead_minutes=30, house_number="10"
            )
            subs2 = mgr.get_user_power_outage_subscriptions(222)
            assert [(s["house_number"], s["lead_minutes"]) for s in subs2] == [("10", 30), ("229a", 60)]

            assert mgr.remove_power_outage_subscription(222, "armii krajowej", house_number="229a") is True
            subs2_after = mgr.get_user_power_outage_subscriptions(222)
            assert [s["house_number"] for s in subs2_after] == ["10"]
        finally:
            mgr.close()


async def test_cog_house_number_subscribe_check_poll_and_unsubscribe(db_manager, mock_bot):
    uid = 808
    cog = PowerOutagesCog(mock_bot, db_manager)
    send_dm = mock_bot.get_user.return_value.send = AsyncMock()

    def _ctx():
        c = MagicMock()
        c.author = SimpleNamespace(id=uid)
        c.guild = None
        c.interaction = None
        c.send = AsyncMock()
        return c

    # Validation errors
    ctx = _ctx()
    await cog.power_subscribe.callback(cog, ctx, street="Armii Krajowej", house_number="abc")
    assert "Invalid house number format" in ctx.send.await_args.kwargs["content"]

    ctx = _ctx()
    await cog.power_subscribe.callback(cog, ctx, street=None, house_number="229a")
    assert "specify a street name" in ctx.send.await_args.kwargs["content"]

    o_other = _build_outage(outage_id="ak-10", message="Katowice: Armii Krajowej nr 10, 12.")
    o_match = _build_outage(outage_id="ak-229", message="Katowice: Armii Krajowej nr 229 A, 231.")

    now_utc = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    ctx = _ctx()
    with (
        patch("cogs.power_outages.utc_now", return_value=now_utc),
        patch("api_clients.tauron_outages_client.get_katowice_outages", return_value=[o_other, o_match]),
    ):
        await cog.power_subscribe.callback(cog, ctx, street="Armii Krajowej 229a", lead_minutes=60)

    embed = ctx.send.await_args.kwargs["embed"]
    assert "Armii Krajowej 229a" in embed.description
    assert any("Currently Matching Outages (1)" in f.name for f in embed.fields)

    subs = db_manager.get_user_power_outage_subscriptions(uid)
    assert len(subs) == 1
    assert subs[0]["street_key"] == "armii krajowej"
    assert subs[0]["house_number"] == "229a"
    # Only the matching outage was seeded
    assert db_manager.get_power_outage_notification_state(uid, "ak-229") is not None
    assert db_manager.get_power_outage_notification_state(uid, "ak-10") is None

    # /power check with house number
    ctx = _ctx()
    with (
        patch("cogs.power_outages.utc_now", return_value=now_utc),
        patch("api_clients.tauron_outages_client.get_katowice_outages", return_value=[o_other, o_match]),
    ):
        await cog.power_check.callback(cog, ctx, street="Armii Krajowej", house_number="229a")
    check_embed = ctx.send.await_args.kwargs["embed"]
    assert "Armii Krajowej 229a (1)" in check_embed.title

    # Poll sends DM only for newly discovered matching outage (ak-229b), NOT ak-10
    o_new_match = _build_outage(outage_id="ak-229-new", message="Katowice: Armii Krajowej od 220 do 235.")
    with (
        patch("cogs.power_outages.utc_now", return_value=now_utc),
        patch("api_clients.tauron_outages_client.get_katowice_outages", return_value=[o_other, o_match, o_new_match]),
    ):
        await cog.check_power_outages()
    assert send_dm.await_count == 1
    dm_embed = send_dm.await_args.kwargs["embed"]
    matched_field = next(f for f in dm_embed.fields if f.name == "Matched filter")
    assert matched_field.value == "Armii Krajowej 229a"

    # Unsubscribe via autocomplete label removes only that house number
    db_manager.add_power_outage_subscription(uid, "Armii Krajowej", "armii krajowej", house_number="10")
    interaction = SimpleNamespace(user=SimpleNamespace(id=uid))
    choices = await cog._subscribed_street_autocomplete(interaction, "229")
    assert [(c.name, c.value) for c in choices] == [("Armii Krajowej 229a", "Armii Krajowej 229a")]

    ctx = _ctx()
    await cog.power_unsubscribe.callback(cog, ctx, street="Armii Krajowej 229a")
    assert "Armii Krajowej 229a" in ctx.send.await_args.kwargs["content"]
    assert [s["house_number"] for s in db_manager.get_user_power_outage_subscriptions(uid)] == ["10"]


def test_house_number_parser_reviewer_edge_cases():
    m = tauron_outages_client.matches_street
    assert tauron_outages_client.normalize_house_number("05") == "5"
    assert tauron_outages_client.normalize_street_key("ul.") == ""

    # Numbered next street must not leak its digit into the previous street
    assert m("Katowice: Armii Krajowej, 3 Maja nr 20.", "armii krajowej", "229a") is True
    assert m("Katowice: Armii Krajowej nr 10, 3 Maja nr 20.", "armii krajowej", "3") is False
    assert m("Katowice: Armii Krajowej nr 10, 3 Maja nr 20.", "3 maja", "20") is True

    # Missing comma after a range must not stretch the range
    assert m("Katowice: Morawa nr 10-20 30.", "morawa", "25") is False
    assert m("Katowice: Morawa nr 10-20 30.", "morawa", "30") is True

    # Letter continuations and letter-only range ends
    assert m("Katowice: Szczecińska nr 18 A, B i C.", "szczecinska", "18c") is True
    assert m("Katowice: Szczecińska nr 18a-c.", "szczecinska", "18b") is True
    assert m("Katowice: Szczecińska nr 18a-c.", "szczecinska", "18d") is False

    # One-sided lettered range on the same number
    assert m("Katowice: Armii Krajowej nr 229-229c.", "armii krajowej", "229b") is True
    assert m("Katowice: Armii Krajowej nr 229-229c.", "armii krajowej", "229d") is False

    # Slash numbers: the part after '/' is not a separate house number
    assert m("Katowice: Śląska nr 10/2.", "slaska", "10") is True
    assert m("Katowice: Śląska nr 10/2.", "slaska", "2") is False

    # Reversed range is normalized; whitespace house number means 'no filter'
    assert m("Katowice: Morawa nr 47-21.", "morawa", "30") is True
    assert m("Katowice: Śląska nr 3.", "slaska", "   ") is True


def test_migration_is_idempotent_and_keeps_index(tmp_path):
    import sqlite3
    from data_manager import DataManager

    db_path = str(tmp_path / "idem.db")
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE power_outage_subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            city TEXT NOT NULL DEFAULT 'Katowice',
            street_query TEXT NOT NULL DEFAULT '',
            street_key TEXT NOT NULL DEFAULT '*',
            lead_minutes INTEGER NOT NULL DEFAULT 60,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_id, city, street_key)
        )
        """
    )
    # Leftover table from an aborted earlier migration must not break the next one
    conn.execute("CREATE TABLE power_outage_subscriptions_new (id INTEGER)")
    conn.execute(
        "INSERT INTO power_outage_subscriptions (user_id, street_query, street_key) VALUES ('1', 'Morawa', 'morawa')"
    )
    conn.commit()
    conn.close()

    for _ in range(2):  # second open = already migrated
        with patch("data_manager.SQLITE_DB_PATH", db_path):
            mgr = DataManager()
            try:
                subs = mgr.get_user_power_outage_subscriptions(1)
                assert [(s["street_key"], s["house_number"]) for s in subs] == [("morawa", "")]
                idx = mgr._execute_query(
                    "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_power_outage_subs_user'",
                    fetch_one=True,
                )
                assert idx is not None
            finally:
                mgr.close()


def test_remove_subscription_fallback_single_and_ambiguous(db_manager):
    uid = 909
    db_manager.add_power_outage_subscription(uid, "Armii Krajowej", "armii krajowej", house_number="229a")
    # Single numbered subscription: plain removal falls back to it
    assert db_manager.remove_power_outage_subscription(uid, "armii krajowej") is True
    assert db_manager.get_user_power_outage_subscriptions(uid) == []

    db_manager.add_power_outage_subscription(uid, "Armii Krajowej", "armii krajowej", house_number="229a")
    db_manager.add_power_outage_subscription(uid, "Armii Krajowej", "armii krajowej", house_number="10")
    # Ambiguous: refuses to guess
    assert db_manager.remove_power_outage_subscription(uid, "armii krajowej") is False
    assert len(db_manager.get_user_power_outage_subscriptions(uid)) == 2


async def test_unsubscribe_reports_ambiguity_and_actual_removed_label(db_manager, mock_bot):
    uid = 910
    cog = PowerOutagesCog(mock_bot, db_manager)

    def _ctx():
        c = MagicMock()
        c.author = SimpleNamespace(id=uid)
        c.guild = None
        c.interaction = None
        c.send = AsyncMock()
        return c

    db_manager.add_power_outage_subscription(uid, "Armii Krajowej", "armii krajowej", house_number="229a")
    db_manager.add_power_outage_subscription(uid, "Armii Krajowej", "armii krajowej", house_number="10")

    ctx = _ctx()
    await cog.power_unsubscribe.callback(cog, ctx, street="Armii Krajowej")
    msg = ctx.send.await_args.kwargs["content"]
    assert "several subscriptions" in msg and "229a" in msg and "10" in msg
    assert len(db_manager.get_user_power_outage_subscriptions(uid)) == 2

    db_manager.remove_power_outage_subscription(uid, "armii krajowej", house_number="10")
    ctx = _ctx()
    await cog.power_unsubscribe.callback(cog, ctx, street="Armii Krajowej")
    assert "Armii Krajowej 229a" in ctx.send.await_args.kwargs["content"]
    assert db_manager.get_user_power_outage_subscriptions(uid) == []

    # A bare street-type prefix is rejected
    ctx = _ctx()
    await cog.power_subscribe.callback(cog, ctx, street="ul.", house_number="229a")
    assert "at least 2 characters" in ctx.send.await_args.kwargs["content"]
    ctx = _ctx()
    await cog.power_check.callback(cog, ctx, street="ul.")
    assert "street name" in ctx.send.await_args.kwargs["content"]
