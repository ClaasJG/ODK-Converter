from datetime import timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from odk_converter import __main__ as cli
from odk_converter.central import CentralApi
from odk_converter.converter import Converter
from odk_converter.poller import Callback

ENV = {
    "ODK_CENTRAL_URL": "https://central.example.org",
    "ODK_CENTRAL_USER": "converter@example.org",
    "ODK_CENTRAL_PASSWORD": "secret",
    "ODK_PROJECT": "Converter test",
    "TEMPLATES_DIR": str(Path(__file__).parent),  # must exist
    "OUTPUT_DIR": "/nonexistent/output",  # created when the first document is written
}


class RunCall:
    """Captures what main() hands to run() instead of starting the poller."""

    def __init__(self) -> None:
        self.api: CentralApi | None = None
        self.project: str | None = None
        self.callback: Callback | None = None
        self.options: dict[str, int | timedelta] = {}

    def __call__(
        self,
        api: CentralApi,
        project: str,
        callback: Callback,
        *,
        poll_interval: timedelta,
        max_attempts: int,
        attachment_wait: timedelta,
    ) -> int:
        self.api, self.project, self.callback = api, project, callback
        self.options = {
            "poll_interval": poll_interval,
            "max_attempts": max_attempts,
            "attachment_wait": attachment_wait,
        }
        return 0


@pytest.fixture
def run_call(monkeypatch: pytest.MonkeyPatch) -> RunCall:
    captured = RunCall()
    monkeypatch.setattr(cli, "run", captured)
    return captured


ALL_VARS = (*ENV, "ODK_CENTRAL_PASSWORD_FILE", "POLL_INTERVAL", "MAX_ATTEMPTS",
            "ATTACHMENT_WAIT", "FORM_CONFIG_NAME", "LOG_LEVEL")


def invoke(env: dict[str, str], *args: str) -> Result:
    # None removes a variable, so settings from the real environment can't leak in
    clean: dict[str, str | None] = dict.fromkeys(ALL_VARS)
    return CliRunner().invoke(cli.main, list(args), env=clean | env)


def test_defaults_from_environment(run_call: RunCall) -> None:
    result = invoke(ENV)
    assert result.exit_code == 0, result.output
    assert run_call.project == "Converter test"
    assert run_call.options == {
        "poll_interval": timedelta(seconds=60),
        "max_attempts": 5,
        "attachment_wait": timedelta(hours=24),
    }
    assert run_call.api is not None
    assert run_call.api.client.config.central.username == "converter@example.org"
    assert isinstance(run_call.callback, Converter)
    assert run_call.callback.templates_dir == Path(ENV["TEMPLATES_DIR"])
    assert run_call.callback.output_dir == Path(ENV["OUTPUT_DIR"])
    assert run_call.callback.config_name == "_config.xlsx"


def test_overrides(run_call: RunCall) -> None:
    env = ENV | {"POLL_INTERVAL": "10s", "MAX_ATTEMPTS": "2", "ATTACHMENT_WAIT": "1h30m",
                 "LOG_LEVEL": "debug"}
    result = invoke(env)
    assert result.exit_code == 0, result.output
    assert run_call.options == {
        "poll_interval": timedelta(seconds=10),
        "max_attempts": 2,
        "attachment_wait": timedelta(hours=1, minutes=30),
    }


def test_password_from_file(run_call: RunCall, tmp_path: Path) -> None:
    f = tmp_path / "pw"
    f.write_text("from-file\n")
    env = {k: v for k, v in ENV.items() if k != "ODK_CENTRAL_PASSWORD"}
    result = invoke(env | {"ODK_CENTRAL_PASSWORD_FILE": str(f)})
    assert result.exit_code == 0, result.output
    assert run_call.api is not None
    assert run_call.api.client.config.central.password == "from-file"


@pytest.mark.parametrize("missing", ["ODK_PROJECT", "ODK_CENTRAL_PASSWORD", "TEMPLATES_DIR"])
def test_missing_settings(run_call: RunCall, missing: str) -> None:
    result = invoke({k: v for k, v in ENV.items() if k != missing})
    assert result.exit_code == 2
    assert run_call.project is None


@pytest.mark.parametrize(
    "override",
    [
        {"MAX_ATTEMPTS": "0"},
        {"POLL_INTERVAL": "x"},
        {"POLL_INTERVAL": "60"},  # a unit is required
        {"POLL_INTERVAL": "0s"},
        {"ATTACHMENT_WAIT": "-1h"},
        {"LOG_LEVEL": "chatty"},
        {"TEMPLATES_DIR": "/nonexistent/templates"},
    ],
)
def test_invalid_values(run_call: RunCall, override: dict[str, str]) -> None:
    result = invoke(ENV | override)
    assert result.exit_code == 2
    assert run_call.project is None


def test_form_config_name(run_call: RunCall) -> None:
    result = invoke(ENV | {"FORM_CONFIG_NAME": "steuerung.xlsx"})
    assert result.exit_code == 0, result.output
    assert isinstance(run_call.callback, Converter)
    assert run_call.callback.config_name == "steuerung.xlsx"


def test_command_line_options_override_environment(run_call: RunCall) -> None:
    result = invoke(ENV, "--poll-interval", "2m", "--attachment-wait", "2d")
    assert result.exit_code == 0, result.output
    assert run_call.options["poll_interval"] == timedelta(minutes=2)
    assert run_call.options["attachment_wait"] == timedelta(days=2)


def test_password_and_password_file_are_exclusive(run_call: RunCall, tmp_path: Path) -> None:
    f = tmp_path / "pw"
    f.write_text("from-file\n")
    result = invoke(ENV, "--central-password-file", str(f))  # password also set in ENV
    assert result.exit_code == 2
    assert "exactly 1" in result.output
    assert run_call.project is None


def test_help_lists_environment_variables() -> None:
    result = invoke({}, "--help")
    assert result.exit_code == 0
    for name in ALL_VARS:
        assert name in result.output
