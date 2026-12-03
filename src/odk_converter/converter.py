"""The poller callback: turn a submission into documents and write them."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Protocol

from .poller import NewSubmission
from .templates import build_values, folder_name, load_jobs, render_documents, write_documents

log = logging.getLogger(__name__)


class AttachmentSource(Protocol):
    def download_attachments(
        self, project_id: int, form_id: str, instance_id: str
    ) -> dict[str, bytes]: ...


def local_now() -> datetime:
    return datetime.now().astimezone()


class Converter:
    """Renders the templates in ``templates_dir/<form title>/`` into ``output_dir``.

    The paths below ``output_dir`` come from the form's config file (default without one:
    ``<form title>/<submission id>/<template>``).

    Raises if anything goes wrong, so the poller keeps the submission and retries.
    """

    def __init__(
        self,
        api: AttachmentSource,
        templates_dir: Path,
        output_dir: Path,
        *,
        config_name: str = "_config.xlsx",
        clock: Callable[[], datetime] = local_now,
    ) -> None:
        self.api = api
        self.templates_dir = templates_dir
        self.output_dir = output_dir
        self.config_name = config_name
        self.clock = clock

    def __call__(self, sub: NewSubmission) -> None:
        # Read the templates first: a missing folder fails before any download.
        folder = folder_name(sub.form_title)
        jobs = load_jobs(self.templates_dir / folder, self.config_name)
        attachments = self.api.download_attachments(sub.project_id, sub.form_id, sub.instance_id)
        values = build_values(sub, self.clock())
        documents = render_documents(jobs, values, attachments, self.output_dir)
        write_documents(documents)
        if not documents:
            log.info("%s/%s: no guard matched, no documents", sub.form_id, sub.instance_id)
        for document in documents:
            log.info("%s/%s: wrote %s", sub.form_id, sub.instance_id, document.path)
