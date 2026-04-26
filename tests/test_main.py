# ABOUTME: Tests for Herald entry point (main module)
# ABOUTME: Validates startup, configuration validation, and error exits

from unittest.mock import MagicMock, patch

import pytest

from herald import main as main_module


class TestMain:
    """Tests for the main() entry point."""

    def test_main_exits_when_settings_load_fails(self):
        """Should sys.exit(1) when get_settings raises."""
        with (
            patch.object(main_module, "get_settings", side_effect=RuntimeError("boom")),
            pytest.raises(SystemExit) as exc_info,
        ):
            main_module.main()

        assert exc_info.value.code == 1

    def test_main_exits_when_validate_ready_returns_errors(self, tmp_path):
        """Should sys.exit(1) when settings.validate_ready() returns errors."""
        fake_settings = MagicMock()
        fake_settings.validate_ready.return_value = ["TELEGRAM_BOT_TOKEN is required"]

        with (
            patch.object(main_module, "get_settings", return_value=fake_settings),
            pytest.raises(SystemExit) as exc_info,
        ):
            main_module.main()

        assert exc_info.value.code == 1

    def test_main_runs_uvicorn_with_valid_config(self, tmp_path):
        """Should call create_app and uvicorn.run when settings validate."""
        fake_settings = MagicMock()
        fake_settings.validate_ready.return_value = []
        fake_settings.second_brain_path = tmp_path
        fake_settings.allowed_telegram_user_ids = [1]
        fake_settings.webhook_path = "/webhook"
        fake_settings.host = "127.0.0.1"
        fake_settings.port = 8080

        fake_app = MagicMock()

        with (
            patch.object(main_module, "get_settings", return_value=fake_settings),
            patch.object(main_module, "create_app", return_value=fake_app) as mock_create,
            patch.object(main_module, "uvicorn") as mock_uvicorn,
        ):
            main_module.main()

        mock_create.assert_called_once_with(fake_settings)
        mock_uvicorn.run.assert_called_once_with(
            fake_app,
            host="127.0.0.1",
            port=8080,
            log_level="info",
        )
