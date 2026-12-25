"""Local, read-only file previews. Documents are returned as data, never as executable markup."""

import base64
import csv
import io
import os
import zipfile

from .. import charts, diagrams, ingest, net
from .project import MAX_TEXT, MAX_UPLOAD, WorkspaceError, _ext, raw_path

MAX_ROWS, MAX_COLS = 500, 80
MAX_CHARS = 500_000
MAX_BLOCKS = 3000


def _grid(rows, limit=MAX_CHARS):
    result, clipped = [], False
    for row in rows:
        if len(result) >= MAX_ROWS or limit <= 0:
            clipped = True
            break
        cells = []
        for cell in row:
            if len(cells) >= MAX_COLS or limit <= 0:
                clipped = True
                break
            value = "" if cell is None else str(cell)
            if len(value) > min(limit, 4000):
                value = value[:min(limit, 4000)] + "…"
                clipped = True
            limit -= len(value) + 1
            cells.append(value)
        result.append(cells)
    return {"kind": "table", "rows": result, "truncated": clipped}


def _workbook(path, sheet):
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True, keep_links=False)
    try:
        sheets = book.worksheets
        if not 0 <= sheet < len(sheets):
            raise WorkspaceError("Worksheet not found.", 404)
        tab = sheets[sheet]
        rows = tab.iter_rows(max_row=min(tab.max_row or MAX_ROWS + 1, MAX_ROWS + 1),
                             max_col=min(tab.max_column or MAX_COLS + 1, MAX_COLS + 1), values_only=True)
        return {**_grid(rows), "sheet": sheet, "sheets": [s.title for s in sheets]}
    finally:
        book.close()


def _word(path):
    from docx import Document
    from docx.oxml.ns import qn
    from docx.table import Table

    doc = Document(path)
    for item in doc.iter_inner_content():
        if isinstance(item, Table):
            yield _grid(([cell.text for cell in row.cells] for row in item.rows))
            continue
        style = item.style.name if item.style else ""
        if item.text.strip():
            kind = ("title" if style == "Title" else "heading" if style.startswith("Heading") else
                    "list" if style.startswith("List") else "paragraph")
            yield {"kind": kind, "text": item.text}
        for image in item._p.xpath(".//a:blip"):
            part = doc.part.related_parts.get(image.get(qn("r:embed")))
            if part is not None:
                yield {"kind": "image", "mime": part.content_type, "data": part.blob}


def _slides(path):
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    for number, slide in enumerate(Presentation(path).slides, 1):
        yield {"kind": "slide", "text": f"Slide {number}"}
        for shape in slide.shapes:
            if shape.has_table:
                yield _grid(([cell.text for cell in row.cells] for row in shape.table.rows))
            elif shape.has_text_frame and shape.text.strip():
                yield {"kind": "heading" if shape == slide.shapes.title else "paragraph", "text": shape.text}
            elif shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                yield {"kind": "image", "mime": shape.image.content_type, "data": shape.image.blob}


def _document(items):
    blocks, clipped = [], False
    remaining, images, cells = MAX_CHARS, 6_000_000, 40_000
    for block in items:
        if len(blocks) >= MAX_BLOCKS or remaining <= 0 or cells <= 0:
            clipped = True
            break
        if block["kind"] == "image":
            data = block.pop("data")
            if block["mime"] not in ("image/png", "image/jpeg", "image/gif", "image/webp") or len(data) > images:
                clipped = True
                continue
            images -= len(data)
            block["src"] = f"data:{block['mime']};base64," + base64.b64encode(data).decode("ascii")
        elif block["kind"] == "table":
            cells -= sum(map(len, block["rows"]))
            remaining -= sum(len(s) for row in block["rows"] for s in row)
            clipped |= block["truncated"]
        else:
            clipped |= len(block["text"]) > remaining
            block["text"] = block["text"][:remaining]
            remaining -= len(block["text"])
        blocks.append(block)
    return {"kind": "document", "blocks": blocks, "truncated": clipped}


def preview_file(run: str, rel: str, text: str | None = None, sheet: int = 0) -> dict:
    """Preview a project file. The optional CSV buffer shows edits without saving them."""
    path = raw_path(run, rel)
    ext, size = _ext(rel), os.path.getsize(path)
    if ext in (".docx", ".xlsx", ".pptx"):
        try:
            if size > MAX_UPLOAD:
                raise WorkspaceError("This Office file is too large to preview. Download it to view it.", 413)
            with zipfile.ZipFile(path) as package:
                if sum(entry.file_size for entry in package.infolist()) > 2 * MAX_UPLOAD:
                    raise WorkspaceError("This Office file expands beyond the preview limit.", 413)
            if ext == ".xlsx":
                return _workbook(path, sheet)
            return _document(_word(path) if ext == ".docx" else _slides(path))
        except WorkspaceError:
            raise
        except ImportError as exc:
            raise WorkspaceError("Install the updated requirements and restart PaperScriptor to preview this file.", 503) from exc
        except Exception as exc:
            raise WorkspaceError("Could not open this Office file. It may be damaged or password protected.", 415) from exc
    if ext in (".doc", ".xls", ".ppt"):
        raise WorkspaceError(f"Save this file as {ext}x or PDF to preview it here.", 415)
    if text is None:
        with open(path, "rb") as f:
            data = f.read(MAX_TEXT)
        if b"\x00" in data[:8192] and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
            raise WorkspaceError("No preview for this binary format. Download the file to open it.", 415)
        text = ingest._decode(data)
    if ext == ".drawio":
        found: dict = {"kind": "diagram", "png": "", "notes": [], "truncated": False, "edit": net.allows("drawio"), "xml": text if text.strip() else diagrams.EMPTY}
        try:
            png, found["notes"] = diagrams.draw(found["xml"], "png")
            found["png"] = base64.b64encode(png).decode("ascii")
        except charts.SpecError as exc:
            found["notes"] = [str(exc)]
        return found
    if ext in (".csv", ".tsv"):
        if len(text) > MAX_TEXT:
            raise WorkspaceError("The table is too large to preview.", 413)
        try:
            rows = csv.reader(io.StringIO(text.lstrip("\ufeff"), newline=None), delimiter="\t" if ext == ".tsv" else ",")
            grid = _grid(rows)
            grid["truncated"] |= size > MAX_TEXT
            return grid
        except csv.Error as exc:
            raise WorkspaceError("Could not read the table. Switch to Source to check the file.", 415) from exc
    return {"kind": "text", "text": text[:MAX_CHARS], "truncated": len(text) > MAX_CHARS or size > MAX_TEXT}
