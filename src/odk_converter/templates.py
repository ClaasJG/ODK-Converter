"""Per-form templates: which documents a submission produces and how they are rendered.

The format is described for template authors in TEMPLATES.md. Rendering happens in memory.
"""

from __future__ import annotations

import contextlib
import io
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Any

import openpyxl
import xltpl.image
from docx.shared import Mm
from docxtpl import DocxTemplate, InlineImage
from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor, TwoCellAnchor
from openpyxl.utils.units import pixels_to_EMU, points_to_pixels
from openpyxl.worksheet.worksheet import Worksheet
from PIL import Image, ImageOps
from xltpl.writerx import BookWriter

from .poller import NewSubmission

log = logging.getLogger(__name__)

TEMPLATE_SUFFIXES = (".docx", ".xlsx")
# Output path of every template when the form folder has no config file.
DEFAULT_OUTPUT = "{{ submission.form_title }}/{{ submission.id }}/{{ template }}"
# Allowed in a file or folder name: letters and digits of any script (incl. umlauts),
# "_", space and - . , ( ) + &. Everything else becomes "_".
_UNSAFE = re.compile(r"[^\w .,()+&-]")

Values = dict[str, Any]  # placeholder name -> value


class TemplateError(Exception):
    """A problem with the templates or the config file of a form."""


@dataclass(frozen=True)
class Job:
    """One document to produce: ``template`` rendered to ``output`` if ``guard`` holds."""

    template: Path
    output: str  # Jinja text, relative to the form's output folder
    guard: str | None = None


@dataclass(frozen=True)
class Document:
    path: Path
    content: bytes


def _is_template(path: Path, config_name: str) -> bool:
    return (
        path.is_file()
        and path.suffix.lower() in TEMPLATE_SUFFIXES
        and path.name != config_name
        and not path.name.startswith((".", "~$"))  # hidden and Office/LibreOffice lock files
    )


def load_jobs(form_dir: Path, config_name: str) -> list[Job]:
    """The jobs of a form: from its config file if there is one, else every template."""
    if not form_dir.is_dir():
        raise TemplateError(f"no template folder {form_dir}")
    config = form_dir / config_name
    if config.is_file():
        return _read_config(config, form_dir)
    templates = sorted(p for p in form_dir.iterdir() if _is_template(p, config_name))
    if not templates:
        raise TemplateError(f"no templates (*.docx, *.xlsx) in {form_dir}")
    return [Job(p, DEFAULT_OUTPUT) for p in templates]


def _cell_text(value: object) -> str | None:
    text = "" if value is None else str(value).strip()
    return text or None


def _read_config(config: Path, form_dir: Path) -> list[Job]:
    workbook = openpyxl.load_workbook(config, read_only=True, data_only=True)
    try:
        rows = list(workbook.worksheets[0].iter_rows(values_only=True))
    finally:
        workbook.close()
    if not rows:
        raise TemplateError(f"{config.name}: the first sheet is empty")
    header = [(_cell_text(v) or "").lower() for v in rows[0]]
    for required in ("template", "output"):
        if required not in header:
            raise TemplateError(f"{config.name}: column {required!r} is missing in row 1")
    columns = ("template", "output", "guard")
    col: dict[str, int] = {name: header.index(name) for name in columns if name in header}

    def cell(row: tuple[object, ...], name: str) -> str | None:
        i = col.get(name)
        return _cell_text(row[i]) if i is not None and i < len(row) else None

    jobs = []
    for number, row in enumerate(rows[1:], start=2):
        template, output, guard = cell(row, "template"), cell(row, "output"), cell(row, "guard")
        if template is None and output is None and guard is None:
            continue
        where = f"{config.name} row {number}"
        if template is None or output is None:
            raise TemplateError(f"{where}: 'template' and 'output' are both required")
        path = form_dir / template
        if path.parent != form_dir or not _is_template(path, config.name):
            raise TemplateError(f"{where}: {template!r} is no .docx/.xlsx file in {form_dir}")
        jobs.append(Job(path, output, guard))
    return jobs


def build_values(sub: NewSubmission, now: datetime) -> Values:
    """Placeholders for one submission: its fields plus ``submission``, ``today``, ``now``."""
    fields = {k: v for k, v in sub.data.items() if not k.startswith("__")}
    system = sub.data.get("__system", {})
    return fields | {
        "submission": {
            "id": sub.instance_id.removeprefix("uuid:"),
            "instance_id": sub.instance_id,
            "submitted_at": sub.submitted_at,
            "submitter": system.get("submitterName"),
            "form_id": sub.form_id,
            "form_title": sub.form_title,
            "form_version": sub.form_version,
        },
        "today": now.date(),
        "now": now,
    }


def _file_name_part(value: object) -> str:
    """Every ``{{ … }}`` in an output path: no separators or reserved characters."""
    text = _UNSAFE.sub("_", "" if value is None else str(value)).strip()
    return text or "_"


def folder_name(title: str) -> str:
    """A form title as a single folder name (no separators, never ``.`` or ``..``)."""
    name = _file_name_part(title)
    return "_" if name in {".", ".."} else name


_names = SandboxedEnvironment(undefined=StrictUndefined, finalize=_file_name_part)
_expressions = SandboxedEnvironment(undefined=StrictUndefined)


def _output_path(job: Job, values: Values, out_dir: Path) -> Path:
    text = _names.from_string(job.output).render(values | {"template": job.template.name})
    relative = PurePosixPath(text.strip())
    if relative.is_absolute() or "\\" in text or not relative.parts or any(
        part in ("", ".", "..") for part in relative.parts
    ):
        raise TemplateError(f"output {job.output!r} gives the invalid path {text!r}")
    suffix = job.template.suffix.lower()
    if relative.suffix.lower() != suffix:
        relative = relative.with_name(relative.name + suffix)
    return out_dir.joinpath(*relative.parts)


def _guard_holds(job: Job, values: Values) -> bool:
    if job.guard is None:
        return True
    return bool(_expressions.compile_expression(job.guard, undefined_to_none=False)(**values))


ImageFunction = Callable[..., object]
_ORIENTATION = 0x0112  # EXIF tag


def _photo(attachments: Mapping[str, bytes], name: str | None) -> bytes | None:
    """The attachment, turned upright if its EXIF data says it was taken rotated.

    Phones store pictures as shot and only flag the rotation; Word and Excel do not all
    honour the flag. None (and a warning) if the attachment is missing.
    """
    data = attachments.get(name or "")
    if data is None:
        if name:
            log.warning("attachment %r is missing, leaving it out", name)
        return None
    image = Image.open(BytesIO(data))
    if image.getexif().get(_ORIENTATION, 1) == 1:
        return data
    upright = ImageOps.exif_transpose(image)
    buffer = BytesIO()
    upright.save(buffer, image.format or "PNG")
    return buffer.getvalue()


def _docx_images(tpl: DocxTemplate, attachments: Mapping[str, bytes]) -> ImageFunction:
    def image(name: str | None, width: float | None = None, height: float | None = None) -> object:
        """``{{ image(photo, width=40) }}``; width and height in mm, both = fit into box."""
        data = _photo(attachments, name)
        if data is None:
            return ""
        if width is not None and height is not None:
            w_px, h_px = Image.open(BytesIO(data)).size
            if w_px / h_px > width / height:
                height = None
            else:
                width = None
        return InlineImage(
            tpl,
            BytesIO(data),
            width=Mm(width) if width is not None else None,
            height=Mm(height) if height is not None else None,
        )

    return image


def _png(image: Image.Image) -> bytes:
    buffer = BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


# xltpl only takes pictures opened from a file (PIL ImageFile), not Image.new() objects.
_INVISIBLE_PNG = _png(Image.new("RGBA", (1, 1), (0, 0, 0, 0)))


def _xlsx_images(attachments: Mapping[str, bytes], missing: list[object]) -> ImageFunction:
    def image(name: str | None, width: float | None = None, height: float | None = None) -> object:
        """``{% img image(photo, 4, 3) %}``: the picture fills the placeholder picture.

        With width and height (only their ratio counts) the photo is fitted into that
        aspect ratio first, with transparent margins, so it is not stretched.
        """
        data = _photo(attachments, name)
        if data is None:
            # Without a replacement xltpl keeps the placeholder picture. A stand-in takes
            # its place and is removed before saving (_drop_missing), so no picture remains.
            stand_in = Image.open(BytesIO(_INVISIBLE_PNG))
            missing.append(stand_in)
            return stand_in
        if width is not None and height is not None:
            photo = Image.open(BytesIO(data)).convert("RGBA")
            w_px, h_px = photo.size
            if w_px / h_px > width / height:
                box = (w_px, round(w_px * height / width))
            else:
                box = (round(h_px * width / height), h_px)
            data = _png(ImageOps.pad(photo, box, color=(0, 0, 0, 0)))
        return Image.open(BytesIO(data))

    return image


def _render_docx(template: Path, values: Values, attachments: Mapping[str, bytes]) -> bytes:
    tpl = DocxTemplate(template)
    tpl.render(values | {"image": _docx_images(tpl, attachments)}, SandboxedEnvironment())
    buffer = BytesIO()
    tpl.save(buffer)
    return buffer.getvalue()


def _column_px(sheet: Worksheet, col: int) -> float:
    """Width of a column (0-based) in pixels; Excel widths count ~7 px per character."""
    for dim in sheet.column_dimensions.values():
        if dim.min is not None and dim.max is not None and dim.min <= col + 1 <= dim.max:
            if dim.customWidth and dim.width:
                return float(dim.width) * 7
    default = sheet.sheet_format.defaultColWidth
    return float(default) * 7 if default else 64.0


def _row_px(sheet: Worksheet, row: int) -> float:
    """Height of a row (0-based) in pixels."""
    dim = sheet.row_dimensions.get(row + 1)
    points = dim.ht if dim is not None and dim.ht else sheet.sheet_format.defaultRowHeight
    return float(points_to_pixels(points or 15))


def _end_marker(sheet: Worksheet, start: AnchorMarker, width: int, height: int) -> AnchorMarker:
    """Cell and offset where a picture of width x height EMU starting at ``start`` ends."""
    col, col_off = start.col, start.colOff + width
    while col_off > (cell := pixels_to_EMU(_column_px(sheet, col))):
        col_off -= cell
        col += 1
    row, row_off = start.row, start.rowOff + height
    while row_off > (cell := pixels_to_EMU(_row_px(sheet, row))):
        row_off -= cell
        row += 1
    return AnchorMarker(col=col, colOff=col_off, row=row, rowOff=row_off)


def _load_xlsx_template(template: Path) -> tuple[BytesIO, list[str]]:
    """The template with xltpl-compatible picture anchors, and its sheet names.

    xltpl fails on pictures with a one-cell anchor (it needs the end cell too); Excel and
    LibreOffice may save placeholder pictures that way. They become two-cell anchors
    with the same position and size.
    """
    workbook = openpyxl.load_workbook(template, rich_text=True)
    for sheet in workbook.worksheets:
        for picture in sheet._images:
            anchor = picture.anchor
            if isinstance(anchor, OneCellAnchor):
                end = _end_marker(sheet, anchor._from, anchor.ext.width, anchor.ext.height)
                picture.anchor = TwoCellAnchor(editAs="oneCell", _from=anchor._from, to=end)
    buffer = BytesIO()
    # importing xltpl patches openpyxl's writer to print "... not Img" for plain pictures
    with contextlib.redirect_stdout(io.StringIO()):
        workbook.save(buffer)
    buffer.seek(0)
    return buffer, workbook.sheetnames


def _drop_missing(workbook: openpyxl.Workbook, missing: list[object]) -> None:
    """Remove the pictures that stand in for missing photos (xltpl's Img.ref is our image)."""
    ids = {id(image) for image in missing}
    for sheet in workbook.worksheets:
        sheet._images = [img for img in sheet._images if id(getattr(img, "ref", None)) not in ids]


def _render_xlsx(template: Path, values: Values, attachments: Mapping[str, bytes]) -> bytes:
    source, sheet_names = _load_xlsx_template(template)
    missing: list[object] = []
    payload = values | {"image": _xlsx_images(attachments, missing)}
    writer = BookWriter(source)
    try:
        writer.render_book([payload | {"tpl_name": n, "sheet_name": n} for n in sheet_names])
        _drop_missing(writer.workbook, missing)
        buffer = BytesIO()
        writer.save(buffer)
    finally:
        # xltpl caches image data by id() in a module-level dict and never clears it;
        # ids are reused, so a later document could get an old picture.
        xltpl.image.data_cache.clear()
    return buffer.getvalue()


def render_documents(
    jobs: list[Job], values: Values, attachments: Mapping[str, bytes], out_dir: Path
) -> list[Document]:
    """Render every job whose guard holds, in memory. Raises on the first problem."""
    documents: dict[Path, Document] = {}
    for job in jobs:
        try:
            if not _guard_holds(job, values):
                log.debug("guard %r is false, skipping %s", job.guard, job.template.name)
                continue
            path = _output_path(job, values, out_dir)
            if path in documents:
                raise TemplateError(f"two documents would be written to {path}")
            render = _render_docx if job.template.suffix.lower() == ".docx" else _render_xlsx
            documents[path] = Document(path, render(job.template, values, attachments))
        except TemplateError:
            raise
        except Exception as e:
            raise TemplateError(f"{job.template.name}: {type(e).__name__}: {e}") from e
    return list(documents.values())


def write_documents(documents: list[Document]) -> None:
    """Write the rendered documents to their final paths (existing files are replaced)."""
    for document in documents:
        document.path.parent.mkdir(parents=True, exist_ok=True)
        document.path.write_bytes(document.content)
