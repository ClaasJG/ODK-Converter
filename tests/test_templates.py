from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Any

import docx
import openpyxl
import pytest
from openpyxl.drawing.image import Image as XlImage
from openpyxl.utils.units import pixels_to_EMU
from PIL import Image

from odk_converter.poller import NewSubmission
from odk_converter.templates import (
    DEFAULT_OUTPUT,
    Job,
    TemplateError,
    build_values,
    load_jobs,
    render_documents,
    write_documents,
)

NOW = datetime(2026, 12, 3, 14, 30, tzinfo=UTC)
CONFIG = "_config.xlsx"


def png(width: int = 30, height: int = 20) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (width, height), (200, 0, 0)).save(buffer, "PNG")
    return buffer.getvalue()


def submission(**fields: Any) -> NewSubmission:  # noqa: ANN401
    data: dict[str, Any] = {
        "__id": "uuid:1234-abcd",
        "__system": {"submitterName": "Erika"},
        "site": "Halle 3",
        "condition": "good",
        "items": [{"item_name": "Kabel", "quantity": 4}, {"item_name": "Stecker", "quantity": 2}],
        "photo": "photo.png",
    } | fields
    return NewSubmission(7, "example", "Beispiel", "uuid:1234-abcd", NOW, "1", data)


def values(**fields: Any) -> dict[str, Any]:  # noqa: ANN401
    return build_values(submission(**fields), NOW)


def make_docx(path: Path, *paragraphs: str) -> Path:
    document = docx.Document()
    for text in paragraphs:
        document.add_paragraph(text)
    document.save(str(path))
    return path


def make_xlsx(path: Path, cells: dict[str, str], image_cell: str | None = None) -> Path:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    for ref, text in cells.items():
        sheet[ref] = text
    if image_cell:  # xltpl replaces a placeholder picture sitting in the cell
        placeholder = XlImage(BytesIO(png(10, 10)))
        sheet.add_image(placeholder, image_cell)
    workbook.save(path)
    return path


def make_config(path: Path, *rows: tuple[str | None, ...]) -> Path:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    for row in rows:
        sheet.append(list(row))
    workbook.save(path)
    return path


def docx_text(content: bytes) -> str:
    return "\n".join(p.text for p in docx.Document(BytesIO(content)).paragraphs)


# ---------------------------------------------------------------- choosing templates


def test_without_config_every_template_is_used(tmp_path: Path) -> None:
    make_docx(tmp_path / "b.docx")
    make_xlsx(tmp_path / "a.xlsx", {})
    for ignored in (".hidden.docx", "~$b.docx", "notes.txt"):
        (tmp_path / ignored).write_text("x")
    assert load_jobs(tmp_path, CONFIG) == [
        Job(tmp_path / "a.xlsx", DEFAULT_OUTPUT),
        Job(tmp_path / "b.docx", DEFAULT_OUTPUT),
    ]


def test_with_config_only_configured_templates(tmp_path: Path) -> None:
    make_docx(tmp_path / "bericht.docx")
    make_docx(tmp_path / "unused.docx")
    make_config(
        tmp_path / CONFIG,
        ("Template", "Output", "Guard"),
        ("bericht.docx", "a/{{ site }}", None),
        (None, None, None),
        ("bericht.docx", "b", "condition == 'damaged'"),
    )
    assert load_jobs(tmp_path, CONFIG) == [
        Job(tmp_path / "bericht.docx", "a/{{ site }}"),
        Job(tmp_path / "bericht.docx", "b", "condition == 'damaged'"),
    ]


def test_config_name_is_configurable(tmp_path: Path) -> None:
    make_docx(tmp_path / "bericht.docx")
    make_config(tmp_path / "steuerung.xlsx", ("template", "output"), ("bericht.docx", "x"))
    assert load_jobs(tmp_path, "steuerung.xlsx") == [Job(tmp_path / "bericht.docx", "x")]


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ([("template",), ("bericht.docx",)], "column 'output' is missing"),
        ([("template", "output"), ("bericht.docx", None)], "row 2: 'template' and 'output'"),
        ([("template", "output"), ("fehlt.docx", "x")], "'fehlt.docx' is no .docx/.xlsx"),
        ([("template", "output"), ("../bericht.docx", "x")], "no .docx/.xlsx"),
    ],
)
def test_bad_config(tmp_path: Path, rows: list[tuple[str | None, ...]], message: str) -> None:
    make_docx(tmp_path / "bericht.docx")
    make_config(tmp_path / CONFIG, *rows)
    with pytest.raises(TemplateError, match=message):
        load_jobs(tmp_path, CONFIG)


def test_missing_form_folder_or_templates(tmp_path: Path) -> None:
    with pytest.raises(TemplateError, match="no template folder"):
        load_jobs(tmp_path / "missing", CONFIG)
    with pytest.raises(TemplateError, match="no templates"):
        load_jobs(tmp_path, CONFIG)


# ---------------------------------------------------------------- output paths and guards


def render_one(
    tmp_path: Path, output: str, guard: str | None = None, **fields: Any  # noqa: ANN401
) -> list[Path]:
    template = make_docx(tmp_path / "t.docx", "x")
    job = Job(template, output, guard)
    documents = render_documents([job], values(**fields), {}, tmp_path / "out")
    return [d.path for d in documents]


def test_default_output_path(tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert render_one(tmp_path, DEFAULT_OUTPUT) == [out / "Beispiel" / "1234-abcd" / "t.docx"]


def test_output_path_with_values_and_date(tmp_path: Path) -> None:
    paths = render_one(tmp_path, "{{ site }}/{{ today.strftime('%Y-%m-%d') }}_bericht")
    assert paths == [tmp_path / "out" / "Halle 3" / "2026-12-03_bericht.docx"]


def test_unsafe_values_cannot_leave_the_folder(tmp_path: Path) -> None:
    paths = render_one(tmp_path, "{{ site }}", site="../../etc/pass:wd")
    assert paths == [tmp_path / "out" / ".._.._etc_pass_wd.docx"]
    assert render_one(tmp_path, "{{ site }}", site=None) == [tmp_path / "out" / "_.docx"]


def test_only_allowed_characters_stay_in_names(tmp_path: Path) -> None:
    site = "Lager Süd (Nord-Ost) 1.2, A+B & C_D"
    assert render_one(tmp_path, "{{ site }}", site=site) == [tmp_path / "out" / f"{site}.docx"]
    paths = render_one(tmp_path, "{{ site }}", site="a\tb€c'd#e;f%g")
    assert paths == [tmp_path / "out" / "a_b_c_d_e_f_g.docx"]


@pytest.mark.parametrize("output", ["../x", "/abs", "a/../b", "a\\b", "  "])
def test_invalid_output_path(tmp_path: Path, output: str) -> None:
    with pytest.raises(TemplateError, match="invalid path"):
        render_one(tmp_path, output)


def test_extension_is_not_doubled(tmp_path: Path) -> None:
    assert render_one(tmp_path, "bericht.DOCX") == [tmp_path / "out" / "bericht.DOCX"]


def test_guard(tmp_path: Path) -> None:
    assert render_one(tmp_path, "x", "condition == 'damaged'") == []
    assert render_one(tmp_path, "x", "condition == 'damaged'", condition="damaged") != []


def test_unknown_placeholder_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(TemplateError, match="sitee"):
        render_one(tmp_path, "{{ sitee }}")
    with pytest.raises(TemplateError, match="conditon"):
        render_one(tmp_path, "x", "conditon == 'good'")


def test_two_documents_on_one_path(tmp_path: Path) -> None:
    template = make_docx(tmp_path / "t.docx", "x")
    jobs = [Job(template, "same"), Job(template, "same")]
    with pytest.raises(TemplateError, match="two documents"):
        render_documents(jobs, values(), {}, tmp_path)


# ---------------------------------------------------------------- rendering


def test_word_document(tmp_path: Path) -> None:
    template = make_docx(
        tmp_path / "t.docx",
        "Standort: {{ site }} ({{ submission.submitter }}, {{ today.strftime('%d.%m.%Y') }})",
        "{% for item in items %}{{ item.quantity }}x {{ item.item_name }}; {% endfor %}",
        "{{ image(photo, width=40, height=20) }}",
        "{{ image(missing) }}",
    )
    [document] = render_documents(
        [Job(template, "x")], values(missing=None), {"photo.png": png()}, tmp_path
    )
    text = docx_text(document.content)
    assert "Standort: Halle 3 (Erika, 03.12.2026)" in text
    assert "4x Kabel; 2x Stecker;" in text
    assert len(docx.Document(BytesIO(document.content)).inline_shapes) == 1


def test_excel_document(tmp_path: Path) -> None:
    template = make_xlsx(
        tmp_path / "t.xlsx",
        {
            "A1": "{{ site }}",
            "A2": "{% for item in items %}{{ item.item_name }}",
            "B2": "{{ item.quantity }}",
            "A3": "{% endfor %}",
            "C1": "{% img image(photo) %}",
        },
        image_cell="C1",
    )
    [document] = render_documents([Job(template, "x")], values(), {"photo.png": png()}, tmp_path)
    workbook = openpyxl.load_workbook(BytesIO(document.content))
    sheet = workbook.active
    assert sheet is not None
    assert sheet["A1"].value == "Halle 3"
    assert [(r[0].value, r[1].value) for r in sheet.iter_rows(min_row=2, max_row=3)] == [
        ("Kabel", 4),
        ("Stecker", 2),
    ]
    assert len(sheet._images) == 1


def test_excel_without_photo(tmp_path: Path) -> None:
    template = make_xlsx(tmp_path / "t.xlsx", {"C1": "{% img image(photo) %}"}, image_cell="C1")
    [document] = render_documents([Job(template, "x")], values(photo=None), {}, tmp_path)
    sheet = openpyxl.load_workbook(BytesIO(document.content)).active
    assert sheet is not None
    # neither the placeholder nor any stand-in picture is left
    assert sheet._images == []


def test_failure_writes_nothing(tmp_path: Path) -> None:
    good = make_docx(tmp_path / "good.docx", "{{ site }}")
    bad = make_docx(tmp_path / "bad.docx", "{{ site }")
    out = tmp_path / "out"
    with pytest.raises(TemplateError, match="bad.docx"):
        render_documents([Job(good, "good"), Job(bad, "bad")], values(), {}, out)
    assert not out.exists()


def test_write_documents_replaces_existing_files(tmp_path: Path) -> None:
    template = make_docx(tmp_path / "t.docx", "{{ site }}")
    out = tmp_path / "out"
    for site in ("first", "second"):
        write_documents(render_documents([Job(template, "a/b")], values(site=site), {}, out))
    assert docx_text((out / "a" / "b.docx").read_bytes()) == "second"
    assert [p.name for p in out.rglob("*")] == ["a", "b.docx"]


def excel_picture(tmp_path: Path, tag: str, photo: bytes, size: tuple[int, int]) -> Any:  # noqa: ANN401
    template = make_xlsx(tmp_path / "t.xlsx", {"B2": tag})
    workbook = openpyxl.load_workbook(template)
    sheet = workbook.active
    assert sheet is not None
    placeholder = XlImage(BytesIO(png(*size)))
    placeholder.width, placeholder.height = size
    sheet.add_image(placeholder, "B2")  # one-cell anchor, larger than the cell
    workbook.save(template)
    [document] = render_documents([Job(template, "x")], values(), {"photo.png": photo}, tmp_path)
    rendered = openpyxl.load_workbook(BytesIO(document.content)).active
    assert rendered is not None
    [picture] = rendered._images
    return picture


def test_excel_picture_keeps_the_placeholder_size(tmp_path: Path) -> None:
    picture = excel_picture(tmp_path, "{% img image(photo) %}", png(), (160, 120))
    start, end = picture.anchor._from, picture.anchor.to
    assert (start.col, start.row) == (1, 1)
    # default columns are 64 px wide, rows 20 px high: 160 px end half-way into column D,
    # 120 px end at the bottom of the 6th row (B2 + 5 rows)
    assert (end.col, end.row) == (3, 6)
    assert end.colOff == pixels_to_EMU(32)


def test_excel_picture_fitted_into_aspect_ratio(tmp_path: Path) -> None:
    picture = excel_picture(tmp_path, "{% img image(photo, 4, 3) %}", png(30, 30), (160, 120))
    fitted = Image.open(BytesIO(picture._data()))
    assert fitted.size == (40, 30)  # square photo with transparent margins left and right
    alpha = fitted.getchannel("A")
    assert (alpha.getpixel((0, 15)), alpha.getpixel((20, 15))) == (0, 255)


def test_rotated_phone_photo_is_turned_upright(tmp_path: Path) -> None:
    exif = Image.Exif()
    exif[0x0112] = 6  # "rotate 90° clockwise to view"
    buffer = BytesIO()
    Image.new("RGB", (40, 20)).save(buffer, "JPEG", exif=exif)
    picture = excel_picture(tmp_path, "{% img image(photo) %}", buffer.getvalue(), (60, 60))
    assert Image.open(BytesIO(picture._data())).size == (20, 40)


def test_every_excel_sheet_is_rendered(tmp_path: Path) -> None:
    template = make_xlsx(tmp_path / "t.xlsx", {"A1": "{{ site }}"})
    workbook = openpyxl.load_workbook(template)
    workbook.create_sheet("Zweites")["A1"] = "{{ condition }}"
    workbook.save(template)
    [document] = render_documents([Job(template, "x")], values(), {}, tmp_path)
    rendered = openpyxl.load_workbook(BytesIO(document.content))
    assert [(ws.title, ws["A1"].value) for ws in rendered.worksheets] == [
        ("Sheet", "Halle 3"),
        ("Zweites", "good"),
    ]


def test_unknown_placeholder_in_a_template_stays_empty(tmp_path: Path) -> None:
    template = make_docx(tmp_path / "t.docx", "[{{ stie }}]")
    [document] = render_documents([Job(template, "x")], values(), {}, tmp_path)
    assert docx_text(document.content) == "[]"
