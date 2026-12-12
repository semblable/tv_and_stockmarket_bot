from datetime import date, datetime, timezone
from unittest.mock import AsyncMock, patch

from pydantic import SecretStr

from api_clients import hardcover_client, openlibrary_client
from cogs.books import BooksCog


async def test_book_alerts_send_only_unseen_current_year_releases(db_manager, mock_bot):
    author_id = "OL16029248A"
    user_id = 123
    assert db_manager.add_book_author_subscription(1, user_id, author_id, "Brandon Sanderson")
    assert db_manager.mark_user_author_work_seen(user_id, author_id, "OL45153906W")
    send_dm = mock_bot.get_user.return_value.send = AsyncMock()

    with (
        patch("discord.ext.tasks.Loop.start"),
        patch("cogs.books.datetime") as clock,
        patch("cogs.books.settings.HARDCOVER_API_TOKEN", SecretStr("")),
        patch("api_clients.openlibrary_client.requests.get") as get,
    ):
        clock.now.return_value = datetime(2026, 12, 9, tzinfo=timezone.utc)
        get.return_value.status_code = 200
        get.return_value.json.return_value = {
            "docs": [
                {"key": "/works/OL46907446W", "title": "The Way of Kings", "first_publish_year": 2023},
                {"key": "/works/OL1W", "title": "Unknown year"},
                {"key": "/works/OL2W", "title": "Next year", "first_publish_year": 2027},
                {"key": "/works/OL45153906W", "title": "Already seen", "first_publish_year": 2026},
                {"key": "/works/OL45153903W", "title": "King Lopen the First", "first_publish_year": 2026},
            ]
        }
        cog = BooksCog(mock_bot, db_manager)
        cog._is_user_in_dnd = AsyncMock(return_value=False)

        await cog.check_new_books()
        await cog.check_new_books()

        assert get.call_args.kwargs["params"]["q"] == f"author_key:{author_id} AND first_publish_year:[2026 TO 2026]"

    send_dm.assert_awaited_once()
    embed = send_dm.await_args.kwargs["embed"]
    assert embed.description == "**King Lopen the First**"
    assert embed.fields[0].name == "First published"
    assert embed.fields[0].value == "2026"
    assert set(db_manager.get_seen_work_ids_for_user_author(user_id, author_id)) == {"OL45153906W", "OL45153903W"}


async def test_hardcover_alerts_keep_legacy_history_and_deduplicate_coauthors(db_manager, mock_bot):
    user_id = 123
    authors = {"OL16029248A": "Brandon Sanderson", "OL7309103A": "Peter Orullian"}
    for author_id, author_name in authors.items():
        stored_name = author_id if author_name == "Brandon Sanderson" else author_name
        assert db_manager.add_book_author_subscription(1, user_id, author_id, stored_name)
    assert db_manager._execute_query(
        "UPDATE book_author_subscriptions SET created_at = '2026-11-20 12:00:00'", commit=True
    )
    # This work was seen before migration under an author no longer subscribed.
    assert db_manager.mark_user_author_work_seen(user_id, "OL111A", "OL45153906W")
    send_dm = mock_bot.get_user.return_value.send = AsyncMock()

    books = [
        {"id": 1, "title": "The Fires of December", "slug": "duplicate", "release_date": "2026-12-01", "canonical_id": None},
        {"id": 2, "title": "New coauthored work", "slug": "new-book", "release_date": "2026-12-28", "canonical_id": None},
        {"id": 3, "title": "Same story, new edition", "slug": "edition", "release_date": "2026-12-30", "canonical_id": 2},
        {"id": 4, "title": "Before subscribing", "slug": "before", "release_date": "2026-11-15", "canonical_id": None},
        {"id": 5, "title": "Future title", "slug": "future", "release_date": "2027-01-05", "canonical_id": None},
        {"id": 6, "title": "Missing release date", "slug": "missing", "release_date": None, "canonical_id": None},
    ]
    for book in books[:2]:
        book["contributions"] = [{"author": {"name": name}} for name in authors.values()]

    with (
        patch("discord.ext.tasks.Loop.start"),
        patch("cogs.books.datetime") as clock,
        patch("cogs.books.settings.HARDCOVER_API_TOKEN", SecretStr("test-token")),
        patch("api_clients.hardcover_client.requests.post") as post,
        patch("api_clients.openlibrary_client.requests.get") as get,
        patch("api_clients.openlibrary_client.get_author_name", return_value="Brandon Sanderson"),
    ):
        clock.now.return_value = datetime(2027, 1, 3, tzinfo=timezone.utc)
        post.return_value.status_code = 200
        get.return_value.status_code = 200
        get.return_value.json.return_value = {
            "docs": [{
                "key": "/works/OL45153906W", "title": "The Fires of December", "author_name": ["Brandon Sanderson"]
            }]
        }

        def hardcover_response(*args, **kwargs):
            name = kwargs["json"]["variables"]["name"]
            post.return_value.json.return_value = {
                "data": {"authors": [{"id": 1}], "books": books if name == "Brandon Sanderson" else [books[1]]}
            }
            return post.return_value

        post.side_effect = hardcover_response
        cog = BooksCog(mock_bot, db_manager)
        cog._is_user_in_dnd = AsyncMock(side_effect=[True, False, False, False])

        await cog.check_new_books()
        send_dm.assert_not_awaited()
        await cog.check_new_books()
        await cog.check_new_books()
        # If Hardcover is unconfigured later, the Open Library copy should stay seen.
        with patch("cogs.books.settings.HARDCOVER_API_TOKEN", SecretStr("")):
            get.return_value.json.return_value = {
                "docs": [{"key": "/works/OL100W", "title": "New coauthored work", "first_publish_year": 2027}]
            }
            await cog.check_new_books()

        assert post.call_args.kwargs["json"]["variables"]["start"] == "2026-11-05"
        assert get.call_count == 3

    send_dm.assert_awaited_once()
    embed = send_dm.await_args.kwargs["embed"]
    assert embed.description == "**New coauthored work**"
    assert embed.fields[0].value == "2026-12-28"
    assert embed.url == "https://hardcover.app/books/new-book"
    hardcover_ids = db_manager.get_seen_work_ids_for_user_author(user_id, "hardcover")
    assert {work_id for work_id in hardcover_ids if work_id.isdigit()} == {"1", "2"}
    assert db_manager.get_seen_work_ids_for_user_author(user_id, "OL111A") == ["OL45153906W"]


async def test_hardcover_history_lookup_error_defers_only_affected_subscriber(db_manager, mock_bot):
    author_id = "OL16029248A"
    for user_id in (123, 456):
        assert db_manager.add_book_author_subscription(1, user_id, author_id, "Brandon Sanderson")
    assert db_manager._execute_query("UPDATE book_author_subscriptions SET created_at = '2026-11-20'", commit=True)
    assert db_manager.mark_user_author_work_seen(123, author_id, "OL45153906W")
    send_dm = mock_bot.get_user.return_value.send = AsyncMock()
    release = hardcover_client.Release(
        "1", "New book", date(2026, 12, 8), "https://hardcover.app/books/new-book", ("Brandon Sanderson",)
    )

    with (
        patch("discord.ext.tasks.Loop.start"),
        patch("cogs.books.datetime") as clock,
        patch("api_clients.openlibrary_client.get_work_metadata", side_effect=openlibrary_client.OpenLibraryConnectionError),
    ):
        clock.now.return_value = datetime(2026, 12, 9, tzinfo=timezone.utc)
        cog = BooksCog(mock_bot, db_manager)
        cog._is_user_in_dnd = AsyncMock(return_value=False)
        cog._get_hardcover_releases = AsyncMock(return_value=[release])

        await cog.check_new_books()

    mock_bot.get_user.assert_called_once_with(456)
    send_dm.assert_awaited_once()
