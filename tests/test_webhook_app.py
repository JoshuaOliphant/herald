# ABOUTME: Tests for the FastAPI app factory in webhook.py
# ABOUTME: Covers /health endpoint, /webhook endpoint, and lifespan startup/shutdown

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from herald.config import Settings
from herald.executor import ClaudeExecutor, ExecutionResult
from herald.webhook import WebhookHandler, create_app


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    """Build a Settings instance suitable for app creation."""
    base = {
        "telegram_bot_token": "test_token",
        "allowed_telegram_user_ids": [12345],
        "second_brain_path": tmp_path,
    }
    base.update(overrides)
    return Settings(**base)


def _stub_executor() -> ClaudeExecutor:
    """Build a ClaudeExecutor stub with mocked async methods."""
    executor = MagicMock(spec=ClaudeExecutor)
    executor.execute = AsyncMock(
        return_value=ExecutionResult(success=True, output="ack"),
    )
    executor.reset_chat = AsyncMock()
    executor.shutdown = AsyncMock()
    return executor


def _get_handler(app: FastAPI) -> WebhookHandler:
    """Reach into the lifespan closure to retrieve the WebhookHandler instance."""
    for route in app.routes:
        endpoint = getattr(route, "endpoint", None)
        if endpoint is None or endpoint.__closure__ is None:
            continue
        for var_name, cell in zip(
            endpoint.__code__.co_freevars, endpoint.__closure__, strict=False,
        ):
            if var_name == "handler" and isinstance(cell.cell_contents, WebhookHandler):
                return cell.cell_contents
    raise RuntimeError("handler not found")


def test_health_endpoint_returns_healthy(tmp_path):
    """GET /health should return a healthy status payload."""
    settings = _make_settings(tmp_path)

    with patch("herald.webhook.create_executor", return_value=_stub_executor()):
        app = create_app(settings)
        with TestClient(app) as client:
            response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "service": "herald"}


def test_webhook_returns_503_before_handler_ready(tmp_path):
    """POST /webhook should respond 503 when the lifespan hasn't run."""
    settings = _make_settings(tmp_path)

    with patch("herald.webhook.create_executor", return_value=_stub_executor()):
        app = create_app(settings)
        # Use TestClient WITHOUT the `with` block — lifespan does not run
        client = TestClient(app)
        response = client.post("/webhook", json={"update_id": 1})

    assert response.status_code == 503


def test_webhook_processes_update_in_background(tmp_path):
    """POST /webhook should accept payload and dispatch handle_update."""
    settings = _make_settings(tmp_path)

    with patch("herald.webhook.create_executor", return_value=_stub_executor()):
        app = create_app(settings)
        with TestClient(app) as client:
            handler_obj = _get_handler(app)
            handler_obj.handle_update = AsyncMock()

            response = client.post(
                "/webhook",
                json={
                    "update_id": 99,
                    "message": {
                        "from": {"id": 12345},
                        "chat": {"id": 12345},
                        "text": "hi",
                    },
                },
            )

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    handler_obj.handle_update.assert_awaited()


def test_webhook_returns_ok_false_on_invalid_payload(tmp_path):
    """Invalid JSON payload should return ok=False with the error."""
    settings = _make_settings(tmp_path)

    with patch("herald.webhook.create_executor", return_value=_stub_executor()):
        app = create_app(settings)
        with TestClient(app) as client:
            # update_id is required by the model — omitting it triggers validation error
            response = client.post("/webhook", json={"not": "a valid update"})

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert "error" in body


def test_lifespan_starts_and_stops_heartbeat(tmp_path):
    """Lifespan should start scheduler when heartbeat is enabled and stop it on exit."""
    settings = _make_settings(
        tmp_path,
        heartbeat_enabled=True,
        heartbeat_every="1h",
        heartbeat_target="none",
        heartbeat_prompt="check",
    )

    fake_scheduler = MagicMock()
    fake_scheduler.start = MagicMock()
    fake_scheduler.stop = AsyncMock()

    fake_heartbeat_executor = MagicMock()
    fake_heartbeat_executor.shutdown = AsyncMock()

    with (
        patch("herald.webhook.create_executor", return_value=_stub_executor()),
        patch(
            "herald.webhook.HeartbeatScheduler", return_value=fake_scheduler,
        ) as mock_scheduler_cls,
        patch(
            "herald.webhook.HeartbeatExecutor", return_value=fake_heartbeat_executor,
        ) as mock_hb_exec_cls,
    ):
        app = create_app(settings)
        with TestClient(app) as client:
            response = client.get("/health")

    assert response.status_code == 200
    mock_scheduler_cls.assert_called_once()
    mock_hb_exec_cls.assert_called_once()
    fake_scheduler.start.assert_called_once()
    fake_scheduler.stop.assert_awaited_once()
    fake_heartbeat_executor.shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_heartbeat_send_message_wrapper_delegates_to_handler(tmp_path):
    """The send_message_wrapper used by HeartbeatDelivery must call handler._send_message."""
    settings = _make_settings(
        tmp_path,
        heartbeat_enabled=True,
        heartbeat_every="1h",
        heartbeat_target="42",
    )

    captured: dict = {}

    class FakeDelivery:
        def __init__(self, send_message, target):  # noqa: ARG002
            captured["send_message"] = send_message

        async def deliver(self, *args, **kwargs):  # pragma: no cover - not invoked here
            return None

        def record_activity(self, *args, **kwargs):  # pragma: no cover
            return None

    fake_scheduler = MagicMock()
    fake_scheduler.start = MagicMock()
    fake_scheduler.stop = AsyncMock()

    fake_hb_exec = MagicMock()
    fake_hb_exec.shutdown = AsyncMock()

    with (
        patch("herald.webhook.create_executor", return_value=_stub_executor()),
        patch("herald.webhook.HeartbeatDelivery", FakeDelivery),
        patch("herald.webhook.HeartbeatExecutor", return_value=fake_hb_exec),
        patch("herald.webhook.HeartbeatScheduler", return_value=fake_scheduler),
    ):
        app = create_app(settings)
        with TestClient(app) as client:
            # Trigger any request to ensure the lifespan has produced a handler
            client.get("/health")
            handler_obj = _get_handler(app)
            handler_obj._send_message = AsyncMock()

            await captured["send_message"](777, "alert", "HTML")

    handler_obj._send_message.assert_awaited_once_with(777, "alert", parse_mode="HTML")


# Asyncio is imported by the helper above — keep reference
_ = asyncio
