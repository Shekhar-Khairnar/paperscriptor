"""Open common file formats in a temporary project. No Office installation or network needed."""
import io
import sys
import tempfile
from pathlib import Path

from docx import Document
from fastapi.testclient import TestClient
from openpyxl import Workbook
from PIL import Image
from pptx import Presentation

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from paperscriptor import config, latex, server, workspace

PID = "20990107-010203-12345678"
API = f"/api/projects/{PID}"


def sample_files(root):
    run = Path(root) / PID
    paper = run / "paper"
    paper.mkdir(parents=True)
    (paper / "main.tex").write_text("\\documentclass{article}\n\\begin{document}\nHi.\n\\end{document}\n")
    doc = Document()
    doc.add_heading("Study notes", 0)
    doc.add_heading("Observations", 1)
    doc.add_paragraph("Records <script> and other tags are text.")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Group"
    table.cell(0, 1).text = "Score"
    table.cell(1, 0).text = "Test"
    table.cell(1, 1).text = "87"
    pic = io.BytesIO()
    Image.new("RGB", (120, 32), "teal").save(pic, format="PNG")
    doc.add_picture(pic)
    doc.save(paper / "Study notes.docx")
    book = Workbook()
    book.active.append(["Time", "Reading"])
    book.active.append(["Earlier", 0])
    book.create_sheet("Second").append(["=SUM(1,2)", "Example"])
    book.save(paper / "Results.xlsx")
    slides = Presentation()
    slides.slides.add_slide(slides.slide_layouts[0]).shapes.title.text = "Study overview"
    slides.save(paper / "Slides.pptx")
    (paper / "values.csv").write_text('\ufeffName,Note\n"Lee, A","Two\nlines"\n', encoding="utf-8")
    (paper / "scores.tsv").write_text("Name\tScore\nA\t0")
    (paper / "config.json").write_text('{"key":"<example>","ids":[9007199254740993,2]}')
    (paper / "notes.txt").write_text("Original notes")
    (paper / "code.py").write_text("print('example')")
    (paper / "corrupt.docx").write_bytes(b"unreadable")
    (paper / "data.bin").write_bytes(b"\x00\x01")
    workspace.load_state(str(run), "main.tex")
    return paper


def check():
    with tempfile.TemporaryDirectory() as root:
        config.RUNS_DIR = root
        latex.engine = lambda: None
        paper = sample_files(root)
        client = TestClient(server.app)

        def preview(path, status=200, **params):
            res = client.post(API + "/preview", json={"path": path, **params})
            assert res.status_code == status, res.text[:300]
            return res.json()

        word = preview("Study notes.docx")
        assert [b["kind"] for b in word["blocks"]] == ["title", "heading", "paragraph", "table", "image"]
        assert word["blocks"][3]["rows"][1] == ["Test", "87"]
        assert word["blocks"][4]["src"].startswith("data:image/png;base64,")
        assert preview("Slides.pptx")["blocks"][1]["text"] == "Study overview"
        xls = preview("Results.xlsx")
        assert xls["sheets"] == ["Sheet", "Second"] and xls["rows"][1] == ["Earlier", "0"]
        assert preview("Results.xlsx", sheet=1)["rows"][0][0] == "=SUM(1,2)"
        preview("Results.xlsx", 404, sheet=2)
        assert preview("values.csv")["rows"] == [["Name", "Note"], ["Lee, A", "Two\nlines"]]
        assert preview("scores.tsv")["rows"][1] == ["A", "0"]
        assert preview("values.csv", text="A,B\n4,5")["rows"][1] == ["4", "5"]
        clipped = preview("values.csv", text="row\n" * 501)
        assert len(clipped["rows"]) == 500 and clipped["truncated"]
        assert preview("code.py")["text"] == "print('example')"
        assert preview("notes.txt")["text"] == "Original notes"
        for path in ("scores.tsv", "config.json", "notes.txt", "values.csv"):
            res = client.get(API + "/file", params={"path": path})
            assert res.json()["text"] == (paper / path).read_text(encoding="utf-8")
        assert client.get(API + "/file", params={"path": "Study notes.docx"}).status_code == 415
        preview("corrupt.docx", 415)
        preview("data.bin", 415)
        preview("../private.txt", 400)
        preview("missing.docx", 404)
        assert client.get(API).json()["version"] == 1
    print("ALL PREVIEW TESTS PASSED")


if __name__ == "__main__":
    check()
