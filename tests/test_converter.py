from datetime import UTC, datetime
from pathlib import Path

import docx
import pytest

from odk_converter.converter import Converter
from odk_converter.poller import NewSubmission
from odk_converter.templates import TemplateError

NOW = datetime(2026, 12, 3, 14, 30, tzinfo=UTC)
SUB = NewSubmission(
    7, "example", "Beispiel: Halle/Lager", "uuid:1234", NOW, "1",
    {"__id": "uuid:1234", "site": "Halle 3", "photo": None},
)


class FakeApi:
    def __init__(self) -> None:
        self.downloads: list[tuple[int, str, str]] = []

    def download_attachments(
        self, project_id: int, form_id: str, instance_id: str
    ) -> dict[str, bytes]:
        self.downloads.append((project_id, form_id, instance_id))
        return {}


def converter(api: FakeApi, tmp_path: Path) -> Converter:
    return Converter(api, tmp_path / "templates", tmp_path / "output", clock=lambda: NOW)


def test_renders_into_the_forms_output_folder(tmp_path: Path) -> None:
    form_dir = tmp_path / "templates" / "Beispiel_ Halle_Lager"
    form_dir.mkdir(parents=True)
    template = docx.Document()
    template.add_paragraph("{{ site }}")
    template.save(str(form_dir / "bericht.docx"))
    api = FakeApi()

    converter(api, tmp_path)(SUB)

    written = tmp_path / "output" / "Beispiel_ Halle_Lager" / "1234" / "bericht.docx"
    assert docx.Document(str(written)).paragraphs[0].text == "Halle 3"
    assert api.downloads == [(7, "example", "uuid:1234")]


def test_missing_form_folder_fails_before_downloading(tmp_path: Path) -> None:
    api = FakeApi()
    with pytest.raises(TemplateError, match="no template folder"):
        converter(api, tmp_path)(SUB)
    assert api.downloads == []
    assert not (tmp_path / "output").exists()
