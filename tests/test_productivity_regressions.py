import pytest


def test_habit_checkins_executor_fn_calls_keyword_only_args(db_manager):
    """
    Regression test: `DataManager.list_habit_checkins` uses keyword-only args for
    `since_utc` and `limit`. Accidentally passing them positionally will raise TypeError,
    but that error only shows up at runtime (often inside `run_in_executor`).
    """
    from cogs.productivity import _habit_checkins_executor_fn

    fn = _habit_checkins_executor_fn(
        db_manager=db_manager,
        guild_id=0,
        user_id=123,
        habit_id=999999,  # doesn't need to exist; query should just return []
        since_utc="2000-01-01 00:00:00",
        limit=5000,
    )
    out = fn()
    assert isinstance(out, list)


@pytest.mark.asyncio
async def test_vacation_pauses_habits_across_scopes(mock_bot, db_manager):
    """
    Regression test: `/vacation` should pause the user's habits even if invoked from a server
    whose guild_id doesn't match where the habits were created (or if they were created in DMs).
    """
    from cogs.productivity import ProductivityCog

    user_id = 424242
    habit_id = db_manager.create_habit(
        123,  # habit guild scope
        user_id,
        "Test habit",
        [0, 1, 2, 3, 4],
        "18:00",
        "UTC",
        True,
        "2000-01-01 00:00:00",
    )
    assert isinstance(habit_id, int)

    class _Author:
        def __init__(self, uid: int):
            self.id = uid

    class _Guild:
        def __init__(self, gid: int):
            self.id = gid

    class _Ctx:
        def __init__(self):
            self.guild = _Guild(999)  # different from habit's guild_id
            self.author = _Author(user_id)
            self.interaction = None
            self._sent = []

        async def send(self, content=None, **kwargs):
            self._sent.append((content, kwargs))
            return None

    cog = ProductivityCog(mock_bot, db_manager=db_manager)
    ctx = _Ctx()

    # Call the command callback directly (hybrid_command wraps it).
    await cog.vacation.callback(cog, ctx, 3, "")

    h = db_manager.get_habit(123, user_id, int(habit_id))
    assert h is not None
    assert h.get("paused_until") is not None


@pytest.mark.asyncio
async def test_habit_catchup_buttons_bind_user_and_button_individually(mock_bot, db_manager):
    """
    Regression test for B023 closure bugs in HabitDigestView:
    1) Multiple users receiving catch-up digests in one loop pass must each be able
       to click their own buttons (uid_i must not leak from the last loop iteration).
    2) Clicking button #1 must disable button #1, not the last button in the view.
    """
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock, MagicMock, patch
    from cogs.productivity import ProductivityCog

    user1, user2 = 111001, 222002
    for uid in (user1, user2):
        db_manager.set_user_preference(uid, "timezone", "UTC")
        db_manager.set_user_preference(uid, "habit_catchup_enabled", True)
        db_manager.set_user_preference(uid, "habit_catchup_time", "09:00")

    # Two habits for user1, one for user2 (all scheduled every day)
    h1a = db_manager.create_habit(0, user1, "Read", [0, 1, 2, 3, 4, 5, 6], "18:00", "UTC", True, "2026-06-09 18:00:00")
    h1b = db_manager.create_habit(0, user1, "Walk", [0, 1, 2, 3, 4, 5, 6], "18:00", "UTC", True, "2026-06-09 18:00:00")
    db_manager.create_habit(0, user2, "Stretch", [0, 1, 2, 3, 4, 5, 6], "18:00", "UTC", True, "2026-06-09 18:00:00")
    # Backdate created_at so habits existed before "yesterday" (2026-06-09)
    db_manager._execute_query("UPDATE habits SET created_at = '2026-06-01 00:00:00'", commit=True)

    sent_by_uid = {}

    def _get_user(uid):
        u = MagicMock()
        async def _send(content=None, view=None, **kwargs):
            sent_by_uid[uid] = view
        u.send = AsyncMock(side_effect=_send)
        return u

    mock_bot.get_user = MagicMock(side_effect=_get_user)
    cog = ProductivityCog(mock_bot, db_manager=db_manager)

    fake_now = datetime(2026, 6, 10, 9, 5, tzinfo=timezone.utc)
    with patch("cogs.productivity._utc_now", return_value=fake_now):
        await cog.habit_catchup_loop.coro(cog)

    assert user1 in sent_by_uid and user2 in sent_by_uid
    view1 = sent_by_uid[user1]
    assert len(view1.children) == 2
    btn_first, btn_second = view1.children[0], view1.children[1]

    # Wrong user clicking user1's button must be rejected
    wrong_inter = MagicMock()
    wrong_inter.user.id = user2
    wrong_inter.response.send_message = AsyncMock()
    wrong_inter.response.edit_message = AsyncMock()
    await btn_first.callback(wrong_inter)
    wrong_inter.response.send_message.assert_awaited_once()
    assert "isn't for you" in wrong_inter.response.send_message.call_args.args[0]
    assert not btn_first.disabled and not btn_second.disabled

    # User1 clicking the first button must succeed and disable ONLY the first button
    good_inter = MagicMock()
    good_inter.user.id = user1
    good_inter.response.send_message = AsyncMock()
    good_inter.response.edit_message = AsyncMock()
    with patch("cogs.productivity._utc_now", return_value=fake_now):
        await btn_first.callback(good_inter)

    good_inter.response.edit_message.assert_awaited_once()
    assert btn_first.disabled is True
    assert btn_second.disabled is False
    clicked_id = int(btn_first.label.split("#", 1)[1])
    other_id = int(h1b) if clicked_id == int(h1a) else int(h1a)
    checkins_clicked = db_manager.list_habit_checkins(0, user1, clicked_id, since_utc="2026-06-01 00:00:00", limit=10)
    checkins_other = db_manager.list_habit_checkins(0, user1, other_id, since_utc="2026-06-01 00:00:00", limit=10)
    assert len(checkins_clicked) == 1
    assert len(checkins_other) == 0



