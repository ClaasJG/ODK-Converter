"""Command line entry point: ``odk-converter``."""

from __future__ import annotations

import logging
import signal
import sys
import threading
from datetime import timedelta
from functools import partial
from pathlib import Path
from types import FrameType

import click
import cloup
from cloup.constraints import RequireExactly

from . import __version__
from .central import CentralApi
from .converter import Converter
from .duration import Duration
from .poller import Callback, Poller

log = logging.getLogger("odk_converter")

# Every option is read from its environment variable; --help lists the variable names.
env_option = partial(click.option, show_envvar=True, show_default=True)


def configure_logging(level: str) -> None:
    # basicConfig leaves an existing logging setup alone and keeps Python's defaults
    # (stderr handler); only the level and a format with timestamps are set.
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    # urllib3 logs every connection at DEBUG, which would drown LOG_LEVEL=DEBUG.
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    # pyodk logs every failed request with a traceback before raising; the exception
    # is logged again where it is handled, so keep pyodk quiet.
    logging.getLogger("pyodk").setLevel(logging.CRITICAL)


def run(
    api: CentralApi,
    project: str,
    callback: Callback,
    *,
    poll_interval: timedelta,
    max_attempts: int,
    attachment_wait: timedelta,
) -> int:
    stop = threading.Event()

    def request_stop(signum: int, frame: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    try:
        api.login()
        project_id = api.resolve_project(project)
    except Exception as e:
        log.error("cannot start: %s: %s", type(e).__name__, e)
        return 1

    url = api.client.config.central.base_url
    log.info("watching project %r (id %d) on %s.", project, project_id, url)
    poller = Poller(
        api,
        project_id,
        callback,
        poll_interval=poll_interval,
        max_attempts=max_attempts,
        attachment_wait=attachment_wait,
    )
    try:
        poller.run_forever(stop)
    finally:
        api.logout()
        log.info("stopped")
    return 0


@cloup.command(context_settings={"help_option_names": ["-h", "--help"]}, show_constraints=True)
@env_option("--central-url", envvar="ODK_CENTRAL_URL", required=True,
            help="Base URL of ODK Central.")
@env_option("--central-user", envvar="ODK_CENTRAL_USER", required=True,
            help="Web user with the Project Manager role on the project.")
@cloup.option_group(
    "Password",
    env_option("--central-password", envvar="ODK_CENTRAL_PASSWORD", help="The password."),
    env_option("--central-password-file", envvar="ODK_CENTRAL_PASSWORD_FILE",
               type=click.Path(exists=True, dir_okay=False, path_type=Path),
               help="File holding the password (container secrets)."),
    constraint=RequireExactly(1),
)
@env_option("--project", envvar="ODK_PROJECT", required=True,
            help="Name of the project to watch.")
@env_option("--poll-interval", envvar="POLL_INTERVAL", type=Duration(min="1s"),
            default="60s", help="Time between polls, e.g. 30s, 5m.")
@env_option("--max-attempts", envvar="MAX_ATTEMPTS", type=click.IntRange(min=1), default=5,
            help="Failed attempts before a submission is marked 'hasIssues' and skipped.")
@env_option("--attachment-wait", envvar="ATTACHMENT_WAIT", type=Duration(), default="24h",
            help="How long to wait for missing attachments, e.g. 12h, 2d, 1h30m.")
@env_option("--templates-dir", envvar="TEMPLATES_DIR", required=True,
            type=click.Path(exists=True, file_okay=False, path_type=Path),
            help="Folder with one template folder per form, named after its title"
                 " (see TEMPLATES.md).")
@env_option("--output-dir", envvar="OUTPUT_DIR", required=True,
            type=click.Path(file_okay=False, writable=True, path_type=Path),
            help="Where the documents are written; paths below it come from the form config.")
@env_option("--form-config-name", envvar="FORM_CONFIG_NAME", default="_config.xlsx",
            help="Name of the optional config file in a form's template folder.")
@env_option("--log-level", envvar="LOG_LEVEL", default="INFO",
            type=click.Choice(["DEBUG", "INFO", "WARNING", "ERROR"], case_sensitive=False))
@click.version_option(__version__, prog_name="odk-converter")
def main(
    central_url: str,
    central_user: str,
    central_password: str | None,
    central_password_file: Path | None,
    project: str,
    poll_interval: timedelta,
    max_attempts: int,
    attachment_wait: timedelta,
    templates_dir: Path,
    output_dir: Path,
    form_config_name: str,
    log_level: str,
) -> None:
    """Poll ODK Central and process every new submission of a project."""
    if central_password_file is not None:  # the group allows exactly one of the two
        central_password = central_password_file.read_text(encoding="utf-8").strip()
    if not central_password:
        raise click.UsageError("the password is empty")

    configure_logging(log_level.upper())
    api = CentralApi.connect(central_url, central_user, central_password)
    converter = Converter(api, templates_dir, output_dir, config_name=form_config_name)
    sys.exit(run(
        api,
        project,
        converter,
        poll_interval=poll_interval,
        max_attempts=max_attempts,
        attachment_wait=attachment_wait,
    ))


if __name__ == "__main__":
    main()
