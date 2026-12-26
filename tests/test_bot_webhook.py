import base64
import io
import time
from unittest.mock import MagicMock, patch

import pytest
from bot import ReportWebhookRequestHandler, _is_trusted_proxy, _rate_limit, bot, flask_app, run_flask
import config


def test_rate_limit_sliding_window():
    key = "test_user_key"
    limit = 3
    window_s = 2

    # First 3 requests should succeed
    assert _rate_limit(key, limit, window_s) is True
    assert _rate_limit(key, limit, window_s) is True
    assert _rate_limit(key, limit, window_s) is True

    # 4th request exceeds limit
    assert _rate_limit(key, limit, window_s) is False

    # After window passes, new requests are allowed
    time.sleep(2.1)
    assert _rate_limit(key, limit, window_s) is True


@pytest.fixture
def webhook_client():
    import bot as bot_mod

    bot_mod._WEBHOOK_RATE_BUCKETS.clear()
    bot_mod._WEBHOOK_RATE_LAST_SEEN.clear()
    client = flask_app.test_client()
    mock_db = MagicMock()
    mock_db.get_user_id_for_preference_value.return_value = "12345"
    bot.db_manager = mock_db
    bot.loop = MagicMock()
    return client


def _close_coro_sched(coro, loop):
    if hasattr(coro, "close"):
        coro.close()
    return MagicMock()


def test_health_endpoint(webhook_client):
    res_root = webhook_client.get("/")
    assert res_root.status_code == 200
    assert b"Bot is alive and kicking!" in res_root.data

    res_health = webhook_client.get("/health")
    assert res_health.status_code == 200
    assert b"Bot is alive and kicking!" in res_health.data

    # External uptime monitors frequently probe with HEAD requests
    assert webhook_client.head("/").status_code == 200
    assert webhook_client.head("/health").status_code == 200


@pytest.mark.parametrize(
    ("addr", "expected"),
    [
        ("127.0.0.1", True),
        ("::1", True),
        ("10.0.0.5", True),
        ("172.18.0.2", True),
        ("192.168.1.10", True),
        ("fd00::1", True),
        ("::ffff:172.18.0.2", True),
        ("152.70.173.194", False),
        ("203.0.113.50", False),
        ("8.8.8.8", False),
        ("::ffff:8.8.8.8", False),
        ("", False),
        (None, False),
        ("not-an-ip", False),
    ],
)
def test_is_trusted_proxy_classification(addr, expected):
    assert _is_trusted_proxy(addr) is expected


def test_flask_uses_webhook_safe_access_logging(monkeypatch):
    run = MagicMock()
    monkeypatch.setattr(flask_app, "run", run)
    run_flask()
    assert run.call_args.kwargs["request_handler"] is ReportWebhookRequestHandler


@pytest.mark.parametrize("route", ["/webhook/report/", "/webhook/%72eport/", "/webhook//report/"])
def test_webhook_request_logs_redact_credentials(caplog, route):
    handler = ReportWebhookRequestHandler.__new__(ReportWebhookRequestHandler)
    handler.client_address = ("127.0.0.1", 12345)
    handler.command = "POST"
    handler.request_version = "HTTP/1.1"
    handler.path = f"{route}dummy-webhook-credential?param=private-value"
    handler.requestline = f"{handler.command} {handler.path} {handler.request_version}"

    with caplog.at_level("INFO", logger="werkzeug"):
        handler.log_request(202, 12)
        handler.log_error("Bad request syntax (%r)", handler.requestline)
        handler.path = "/health"
        handler.requestline = "GET /health HTTP/1.1"
        handler.command = "GET"
        handler.log_request(200, 10)

    assert '"/webhook/report/[redacted]" 202 12' in caplog.text
    assert "Report webhook request details redacted" in caplog.text
    assert '"GET /health HTTP/1.1" 200 10' in caplog.text
    assert "dummy-webhook-credential" not in caplog.text
    assert "private-value" not in caplog.text


def test_webhook_report_json_success(webhook_client):
    with patch("asyncio.run_coroutine_threadsafe", side_effect=_close_coro_sched) as mock_sched:
        res = webhook_client.post(
            "/webhook/report/valid_token_1",
            json={"content": "Daily summary text", "title": "Report Title"},
        )
        assert res.status_code == 202
        assert res.json == {"ok": True}
        assert mock_sched.called


def test_webhook_report_multipart_file_with_content(webhook_client):
    with patch("asyncio.run_coroutine_threadsafe", side_effect=_close_coro_sched) as mock_sched:
        data = {
            "content": "Check this file out",
            "title": "Document",
            "file": (io.BytesIO(b"file content here"), "sample.pdf"),
        }
        res = webhook_client.post(
            "/webhook/report/valid_token_2",
            data=data,
            content_type="multipart/form-data",
        )
        assert res.status_code == 202
        assert res.json == {"ok": True}
        assert mock_sched.called


def test_webhook_report_multipart_file_without_content(webhook_client):
    # Uploading only a file with no text content should be accepted
    with patch("asyncio.run_coroutine_threadsafe", side_effect=_close_coro_sched) as mock_sched:
        data = {
            "file": (io.BytesIO(b"pure file data"), "snapshot.png"),
        }
        res = webhook_client.post(
            "/webhook/report/valid_token_3",
            data=data,
            content_type="multipart/form-data",
        )
        assert res.status_code == 202
        assert res.json == {"ok": True}
        assert mock_sched.called


def test_webhook_report_base64_in_json(webhook_client):
    encoded = base64.b64encode(b"hello from base64").decode("utf-8")
    with patch("asyncio.run_coroutine_threadsafe", side_effect=_close_coro_sched) as mock_sched:
        res = webhook_client.post(
            "/webhook/report/valid_token_4",
            json={
                "title": "B64 File",
                "file_name": "test.txt",
                "file_base64": encoded,
            },
        )
        assert res.status_code == 202
        assert res.json == {"ok": True}
        assert mock_sched.called


def test_webhook_report_missing_content_and_file(webhook_client):
    res = webhook_client.post(
        "/webhook/report/valid_token_5",
        json={"content": "   "},
    )
    assert res.status_code == 400
    assert res.json == {"ok": False, "error": "missing_content"}


def test_webhook_report_payload_too_large(webhook_client):
    with patch.object(config, "WEBHOOK_MAX_BYTES", 100):
        large_bytes = b"X" * 200
        res = webhook_client.post(
            "/webhook/report/valid_token_6",
            data={"file": (io.BytesIO(large_bytes), "large.bin")},
            content_type="multipart/form-data",
        )
        assert res.status_code == 413
        assert res.json == {"ok": False, "error": "payload_too_large"}


def test_webhook_report_invalid_token(webhook_client):
    bot.db_manager.get_user_id_for_preference_value.return_value = None
    res = webhook_client.post(
        "/webhook/report/non_existent_token",
        json={"content": "Hello"},
    )
    assert res.status_code == 404
    assert res.json == {"ok": False, "error": "invalid_token"}


def test_webhook_rate_limit_blocks_token_enumeration_by_ip(webhook_client):
    from bot import _WEBHOOK_RATE_BUCKETS

    _WEBHOOK_RATE_BUCKETS.clear()
    bot.db_manager.get_user_id_for_preference_value.return_value = None
    with patch.object(config, "WEBHOOK_RATE_LIMIT_PER_MIN", 2):
        # Spoofing the leftmost X-Forwarded-For entry must not bypass per-IP rate limiting
        for idx in range(2):
            res = webhook_client.post(
                f"/webhook/report/probe_token_{idx}",
                json={"content": "Hello"},
                headers={"X-Forwarded-For": f"198.51.100.{idx}, 203.0.113.9"},
            )
            assert res.status_code == 404

        blocked = webhook_client.post(
            "/webhook/report/probe_token_2",
            json={"content": "Hello"},
            headers={"X-Forwarded-For": "198.51.100.99, 203.0.113.9"},
        )
        assert blocked.status_code == 429
        assert blocked.json == {"ok": False, "error": "rate_limited"}


def test_webhook_rate_limit_ignores_spoofed_xff_from_direct_public_ip(webhook_client):
    from bot import _WEBHOOK_RATE_BUCKETS

    _WEBHOOK_RATE_BUCKETS.clear()
    bot.db_manager.get_user_id_for_preference_value.return_value = None
    with patch.object(config, "WEBHOOK_RATE_LIMIT_PER_MIN", 2):
        # Direct public-IP client on port 5000 must not bypass per-IP rate limiting via X-Forwarded-For
        for idx in range(2):
            res = webhook_client.post(
                f"/webhook/report/direct_probe_{idx}",
                json={"content": "Hello"},
                headers={"X-Forwarded-For": f"198.51.100.{idx}"},
                environ_base={"REMOTE_ADDR": "203.0.113.50"},
            )
            assert res.status_code == 404

        blocked = webhook_client.post(
            "/webhook/report/direct_probe_2",
            json={"content": "Hello"},
            headers={"X-Forwarded-For": "198.51.100.99"},
            environ_base={"REMOTE_ADDR": "203.0.113.50"},
        )
        assert blocked.status_code == 429
        assert blocked.json == {"ok": False, "error": "rate_limited"}


def test_rate_limit_evicts_when_bucket_cap_exceeded(monkeypatch):
    import bot as bot_mod

    bot_mod._WEBHOOK_RATE_BUCKETS.clear()
    bot_mod._WEBHOOK_RATE_LAST_SEEN.clear()
    monkeypatch.setattr(bot_mod, "_WEBHOOK_RATE_MAX_BUCKETS", 5)

    # Saturate an attacker key so it becomes rate-limited
    assert _rate_limit("attacker", limit=2, window_s=60) is True
    assert _rate_limit("attacker", limit=2, window_s=60) is True
    assert _rate_limit("attacker", limit=2, window_s=60) is False

    # Flood with distinct single-hit keys; attacker must NOT be evicted first
    for idx in range(10):
        assert _rate_limit(f"cap_key_{idx}", limit=2, window_s=60) is True
    assert len(bot_mod._WEBHOOK_RATE_BUCKETS) <= 5
    assert _rate_limit("attacker", limit=2, window_s=60) is False


def test_webhook_report_accepts_direct_port_5000_and_caddy_proxy_requests(webhook_client):
    with patch("asyncio.run_coroutine_threadsafe", side_effect=_close_coro_sched) as mock_sched:
        direct_res = webhook_client.post(
            "/webhook/report/direct_valid_token",
            json={"content": "CI/CD notify over port 5000"},
            environ_base={"REMOTE_ADDR": "203.0.113.50"},
        )
        assert direct_res.status_code == 202
        assert direct_res.json == {"ok": True}

        proxied_res = webhook_client.post(
            "/webhook/report/caddy_valid_token",
            json={"content": "CI/CD notify via Caddy HTTPS"},
            headers={"X-Forwarded-For": "198.51.100.12"},
            environ_base={"REMOTE_ADDR": "172.18.0.2"},
        )
        assert proxied_res.status_code == 202
        assert proxied_res.json == {"ok": True}
        assert mock_sched.call_count == 2


def test_ready_endpoint_reflects_discord_and_db_state(webhook_client):
    bot.db_manager._execute_query.return_value = {"ok": 1}
    with patch.object(bot, "is_ready", return_value=False):
        res_not_ready = webhook_client.get("/ready")
        assert res_not_ready.status_code == 503
        assert res_not_ready.json["discord_ready"] is False
        assert res_not_ready.json["db_ok"] is True

    with patch.object(bot, "is_ready", return_value=True):
        res_ready = webhook_client.get("/ready")
        assert res_ready.status_code == 200
        assert res_ready.json == {"ok": True, "discord_ready": True, "db_ok": True}

    bot.db_manager._execute_query.side_effect = RuntimeError("db locked")
    with patch.object(bot, "is_ready", return_value=True):
        res_db_err = webhook_client.get("/ready")
        assert res_db_err.status_code == 503
        assert res_db_err.json == {"ok": False, "discord_ready": True, "db_ok": False}


def test_slash_help_embed_overview_command_and_not_found():
    from cogs.help import build_slash_help_embed

    overview = build_slash_help_embed(bot)
    assert "Help" in overview.title
    assert len(overview) <= 6000
    assert any("ping" in (f.value or "") for f in overview.fields)

    detail = build_slash_help_embed(bot, "ping")
    assert detail.title == "Help: /ping"

    # Very long topic must stay well under Discord's 4096-char description cap
    missing = build_slash_help_embed(bot, "x" * 5000)
    assert missing.title == "Help — Not Found"
    assert len(missing.description or "") < 300


@pytest.mark.asyncio
async def test_on_ready_skips_command_resync_on_reconnect(monkeypatch):
    from unittest.mock import AsyncMock
    import bot as bot_mod

    monkeypatch.setattr(bot, "_commands_synced_once", False, raising=False)
    with (
        patch.object(bot, "change_presence", new=AsyncMock()),
        patch.object(bot, "application_info", new=AsyncMock(return_value=MagicMock(id=1, owner="owner"))),
        patch.object(bot.tree, "sync", new=AsyncMock(return_value=[MagicMock()])) as mock_sync,
    ):
        await bot_mod.on_ready()
        first_call_count = mock_sync.await_count
        assert first_call_count >= 1
        assert bot._commands_synced_once is True

        await bot_mod.on_ready()
        assert mock_sync.await_count == first_call_count

