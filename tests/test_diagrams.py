"""Diagrams: from a description to a draw.io file, and from a draw.io file to a PDF. Fake model, fake LaTeX. Offline.
Run: python tests/test_diagrams.py"""
import base64
import io
import json
import os
import re
import sys
import tempfile
import uuid
import zlib
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient  # noqa: E402
from pypdf import PdfReader  # noqa: E402

from paperscriptor import config, diagrams, latex, llm, net, server, workspace  # noqa: E402
from paperscriptor.charts import SpecError  # noqa: E402
from paperscriptor.workspace import live  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
latex.engine = lambda: None
c = TestClient(server.app)


def box(name, **more):
    return {"id": name, "label": name.title(), **more}


def arrows(*pairs):
    return [{"from": p.split(">")[0], "to": p.split(">")[1]} for p in pairs]


def refused(make, *args):
    try:
        make(*args)
    except SpecError as e:
        return str(e)
    raise AssertionError("accepted")


# a field of the wrong type is said plainly, so the model can correct it; never an error of the program
for field in ("edges", "groups", "highlight"):
    for wrong in (True, 3, {"a": "b"}, "x"):
        if (field, wrong) != ("highlight", "x"):
            assert f'"{field}" must be a list' in refused(diagrams.make, {"nodes": [box("x")], field: wrong}), (field, wrong)
    for empty in (None, [], ""):
        diagrams.make({"nodes": [box("x")], field: empty})
notes = live.described({"figures/a.diagram.json": '{"nodes": [{"id": "x", "label": "Test"}], "highlight": true}'}, {})
assert len(notes) == 1 and "must be a list of box ids" in notes[0], notes
notes = live.described({"figures/a.diagram.json": "[1]", "main.tex": "\\begin{figure}\\includegraphics{figures/a}\\end{figure}"}, {})
assert len(notes) == 1 and "wasn't made" in notes[0], notes


def layout(spec, right=True):
    return diagrams.Layout(spec, right, 110)


def crosses(made):
    """Arrows that run through a box they don't belong to."""
    out = []
    for e in made.edges:
        for (x0, y0), (x1, y1) in zip(e.points, e.points[1:]):
            assert abs(x0 - x1) < 1.01 or abs(y0 - y1) < 1.01, f"a slanted arrow {e.a}>{e.b}: {e.points}"
            for n in made.nodes.values():
                x, y, w, h = made.rect(n)
                if n.id not in (e.a, e.b) and not n.dummy and min(x0, x1) < x + w - 1 and max(x0, x1) > x + 1 and min(y0, y1) < y + h - 1 and max(y0, y1) > y + 1:
                    out.append((e.a, e.b, n.id))
    return out


SPECS = {
    "chain": {"nodes": [box(x) for x in "abcd"], "edges": arrows("a>b", "b>c", "c>d")},
    "skip": {"nodes": [box(x) for x in "abcd"], "edges": arrows("a>b", "b>c", "c>d", "a>d", "a>c")},
    "loop": {"nodes": [box(x) for x in "abcd"], "edges": arrows("a>b", "b>c", "c>b", "c>d")},
    "two streams": {"nodes": [box("in", kind="input"), box("s1", group="s"), box("s2", group="s"), box("t1", group="t"), box("t2", group="t"), box("loss", kind="decision"), box("out", kind="output")],
                    "edges": arrows("in>s1", "in>t1", "s1>s2", "t1>t2", "s2>loss", "t2>loss", "s2>out", "loss>s1"), "groups": [{"id": "s", "label": "Student"}, {"id": "t", "label": "Teacher"}]},
    "mixed groups": {"nodes": [box("a", group="x"), box("b"), box("c", group="x"), box("d", group="y"), box("e", group="y"), box("f")],
                     "edges": arrows("a>b", "b>c", "c>d", "a>e", "f>e", "d>e")},
    "alone": {"nodes": [box("a"), box("b", kind="note")]},
}
for name, spec in SPECS.items():
    for right in (True, False):
        made = layout(spec, right)
        assert not crosses(made), (name, right, crosses(made))
        assert not made._collide(), (name, right)
        rects = [made.rect(n) for n in made.nodes.values() if not n.dummy]
        assert not any(diagrams._meet(a, b) for i, a in enumerate(rects) for b in rects[i + 1:]), (name, right, "boxes overlap")
made = layout(SPECS["chain"])
assert len({n.v for n in made.nodes.values()}) == 1 and all(len(e.points) == 2 for e in made.edges), "a chain is a straight line"

wide = {"nodes": [{"id": "n", "label": "Clinical note", "kind": "input"}, {"id": "v", "label": "Table of values", "kind": "input"}, {"id": "t", "label": "Text encoder", "group": "e"},
                  {"id": "b", "label": "Table encoder", "group": "e"}, box("gate", kind="decision"), box("fusion")], "edges": arrows("n>t", "v>b", "t>fusion", "b>fusion", "gate>fusion")}
made = layout(wide, False)
assert all(len(e.points) == 2 for e in made.edges if e.a in "nv") and not crosses(made) and not made._collide(), "wide boxes side by side don't bend the arrows below them"

# ---- the file: every box and arrow, sound XML, the author's part marked ----
spec = {**SPECS["two streams"], "highlight": "s2"}
spec["edges"][0]["label"] = "x < 3 & \"y\""
xml, width, notes = diagrams.make(spec)
cells = diagrams._cells(diagrams._model(xml)[0])
assert width in ("column", "full") and notes == [] and sum(x.edge for x in cells.values()) == 8 and sum(x.vertex for x in cells.values()) == 9
assert next(x for x in cells.values() if x.value == "S2").style["fillColor"] == diagrams.OURS[0]
assert diagrams.make({**spec, "width": "full"})[1] == "full"
assert diagrams.make(spec) == diagrams.make(json.loads(json.dumps(spec))), "the same description gives the same file"

# ---- easy to read: large text in boxes that fit it, bold where it helps, few words, no grid and no page view ----
assert all(diagrams._model(x)[0].get("grid") == "0" and diagrams._model(x)[0].get("page") == "0" for x in (xml, diagrams.EMPTY))
bold = {"nodes": [box("plain"), box("detail", detail="BERT-base"), box("mine", group="g"), box("other", group="g")], "edges": arrows("plain>detail", "detail>mine"), "highlight": ["mine"]}
found = {re.sub("<.*", "", x.value.removeprefix("<b>")): x for x in diagrams._cells(diagrams._model(diagrams.make(bold)[0])[0]).values() if x.vertex}
assert {k: x.style.get("fontStyle") == "1" or x.value.startswith("<b>") for k, x in found.items()} == {"Plain": False, "Detail": True, "Mine": True, "Other": False, "g": True}
assert all(diagrams.text_width(k, float(x.style["fontSize"]), True) < x.w for k, x in found.items()), "the text fits its box"
assert min(diagrams.Drawing(diagrams.make(bold)[0]).sizes) * diagrams.SCALE > diagrams.EASY
lone = {"nodes": [box("a", group="g"), box("b")], "edges": arrows("a>b"), "groups": [{"id": "g", "label": "Our model"}]}
assert "Our model" not in diagrams.make(lone)[0], "no frame around a single box"
wordy = {"nodes": [{"id": "a", "label": "This encoder reads the whole clinical note"}, box("b")], "edges": [{"from": "a", "to": "b", "label": "x < 3 & y"}]}
assert "Too many words" in diagrams.make(wordy)[2][0] and "whole clinical note" in diagrams.make(wordy)[2][0] and "x < 3" not in diagrams.make(wordy)[2][0]

# ---- icons: the one asked for, else one that fits the name; a part of their box; drawn as lines, by the app and by draw.io ----
def icons_of(spec):
    found = diagrams._cells(diagrams._model(diagrams.make(spec)[0])[0])
    names = {d: k for k, d in diagrams.ICONS.items()}
    return {re.sub("<.*", "", found[x.parent].value.removeprefix("<b>")): names[diagrams._is_icon(x.style["image"])[0]] for x in found.values() if x.style.get("shape") == "image"}


drawn = {"nodes": [box("clinical note", kind="input"), box("table encoder", kind="model"), box("gate", icon="chip"), box("store", kind="data"), box("fusion", icon="none"), box("loss", kind="decision", icon="chart"),
                   box("step b", icon="rocket"), box("search", icon=False), box("scores", kind="output", detail="per class")], "edges": arrows("clinical note>table encoder", "table encoder>gate", "gate>scores")}
assert icons_of(drawn) == {"Clinical Note": "document", "Table Encoder": "network", "Gate": "chip", "Scores": "chart"}, icons_of(drawn)
assert icons_of({**drawn, "icons": False}) == {}
picture = diagrams.Drawing(diagrams.make(drawn)[0])
for k, place in picture.places.items():
    if k.endswith("-icon"):
        x, y, w, h = picture.places[k.removesuffix("-icon")]
        assert x < place[0] and place[0] + place[2] < x + w / 2 and y < place[1] and place[1] + place[3] < y + h, "inside its box, before the name"
assert not picture.notes and sum(f'd="{d}"' in picture.svg()[0] for d in diagrams.ICONS.values()) == 4
every = {"nodes": [box(k, icon=k) for k in diagrams.ICONS]}
assert set(icons_of(every).values()) == set(diagrams.ICONS) and diagrams.draw(diagrams.make(every)[0])[0].startswith(b"%PDF")
foreign = base64.b64encode(b'<svg xmlns="http://www.w3.org/2000/svg"><image href="file:///c:/x"/><path stroke="#000000" d="M0 0h9"/></svg>').decode()
for image in (f"data:image/svg+xml,{foreign}", "data:image/svg+xml,###", "http://x/y.svg", ""):
    other = diagrams.Drawing('<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/><mxCell id="p" style="shape=image;image=' + image + ';" vertex="1" parent="1"><mxGeometry width="40" height="40" as="geometry"/></mxCell></root></mxGraphModel>')
    assert "image" in other.notes[0] and "file:" not in other.svg()[0] and "M0 0h9" not in other.svg()[0], "a picture that isn't ours is named, never read"

# ---- drawing: text stays text, the size fits the column ----
pdf, notes = diagrams.draw(xml)
page = PdfReader(io.BytesIO(pdf)).pages[0]
assert notes == [] and float(page.mediabox.width) <= diagrams.WIDTHS[width] + 0.6 and "Student" in page.extract_text(), page.extract_text()
svg = diagrams.draw(xml, "svg")[0].decode()
assert "x &lt; 3 &amp;" in svg and svg.count("<polygon") == 9                              # 8 arrow heads, 1 decision
wide = {"width": "column", "nodes": [box(f"long name {i} {k}") for i in range(7) for k in range(7)], "edges": [{"from": f"long name {i} {k}", "to": f"long name {i + 1} {k}"} for i in range(6) for k in range(7)]}
xml, _, notes = diagrams.make(wide)
assert "is small" in notes[0] and "too small to read" in diagrams.draw(xml)[1][0]
assert float(PdfReader(io.BytesIO(diagrams.draw(xml)[0])).pages[0].mediabox.width) <= 234.6

# ---- a description that can't be drawn says why ----
assert "needs \"nodes\"" in refused(diagrams.make, {}) and "needs \"nodes\"" in refused(diagrams.make, [1])
assert "no box with this id" in refused(diagrams.make, {"nodes": [box("a")], "edges": arrows("a>z")})
assert "isn't a kind" in refused(diagrams.make, {"nodes": [box("a", kind="cloud")]})
assert "Two boxes" in refused(diagrams.make, {"nodes": [box("a"), box("a")]})
assert "isn't a width" in refused(diagrams.make, {"nodes": [box("a")], "width": "huge"})
assert "too many" in refused(diagrams.make, {"nodes": [box(f"n{i}") for i in range(61)]})


# ---- files that draw.io itself saved ----
def page_of(cells, name="Page-1"):
    return f'<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>{cells}</root></mxGraphModel>', name


def file_of(*pages, packed=False):
    out = ""
    for model, name in pages:
        if packed:
            z = zlib.compressobj(9, zlib.DEFLATED, -15)
            model = base64.b64encode(z.compress(quote(model).encode()) + z.flush()).decode()
        out += f'<diagram name="{name}">{model}</diagram>'
    return f'<mxfile host="app.diagrams.net">{out}</mxfile>'


def vertex(i, x, y, w=100, h=40, style="rounded=0;whiteSpace=wrap;html=1;", value="", parent="1"):
    return f'<mxCell id="{i}" value="{value or i}" style="{style}" vertex="1" parent="{parent}"><mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/></mxCell>'


def edge(i, a, b, style="edgeStyle=orthogonalEdgeStyle;rounded=0;html=1;", inner="", value=""):
    return f'<mxCell id="{i}" value="{value}" style="{style}" edge="1" parent="1" source="{a}" target="{b}"><mxGeometry relative="1" as="geometry">{inner}</mxGeometry></mxCell>'


hand = page_of(vertex("A", 0, 0) + vertex("B", 200, 120) + edge("e", "A", "B") + vertex("G", 300, 0, 200, 100, "swimlane;startSize=23;html=1;", "Group") + vertex("C", 20, 40, parent="G")
               + vertex("D", 0, 200, style="ellipse;html=1;", value="&lt;b&gt;Bold&lt;/b&gt;&lt;br&gt;second &lt;i&gt;line&lt;/i&gt;") + edge("f", "D", "B", "html=1;dashed=1;endArrow=open;", value="yes")
               + '<mxCell id="lab" value="later" style="edgeLabel;html=1;" vertex="1" connectable="0" parent="e"><mxGeometry x="0.5" relative="1" as="geometry"><mxPoint as="offset"/></mxGeometry></mxCell>')
for packed in (False, True):
    drawing = diagrams.Drawing(file_of(hand, packed=packed))
    way = drawing.lines["e"]
    assert way[0] == (100, 20) and way[-1] == (200, 140) and len(way) == 4, way                 # out on the right, in on the left, a step between
    assert drawing.places["C"][:2] == (320, 40), "a box in a group stands relative to it"
    assert not drawing.notes and "later" in drawing.svg()[0] and 'stroke-dasharray="3 3"' in drawing.svg()[0]
    assert "Bold" in PdfReader(io.BytesIO(diagrams.draw(file_of(hand, packed=packed))[0])).pages[0].extract_text()
straight = diagrams.Drawing(file_of(page_of(vertex("A", 0, 0) + vertex("B", 200, 10) + edge("e", "A", "B"))))
assert straight.lines["e"] == [(100, 25), (200, 25)], straight.lines                             # level where both boxes reach
turned = diagrams.Drawing(file_of(page_of(vertex("A", 0, 0) + vertex("B", 20, 200) + edge("e", "A", "B", inner='<Array as="points"><mxPoint x="150" y="20"/><mxPoint x="150" y="220"/></Array>'))))
assert turned.lines["e"][0] == (100, 20) and turned.lines["e"][-1] == (120, 220), turned.lines
odd = diagrams.Drawing(file_of(page_of(vertex("A", 0, 0, style="shape=mxgraph.aws4.lambda;html=1;")), page_of("")))
assert "2 pages" in odd.notes[0] and "aws4.lambda" in odd.notes[1] and "export" in odd.notes[1]
assert "empty" in refused(diagrams.draw, diagrams.EMPTY)
for bad in ("", "hello", "<svg/>", "<mxfile><diagram>###</diagram></mxfile>", '<!DOCTYPE x [<!ENTITY a "b">]><mxfile>&a;</mxfile>'):
    assert refused(diagrams.draw, bad)
evil = diagrams.draw(file_of(page_of(vertex("A", 0, 0, style='fillColor=url(http://x/);strokeColor=#000\' onload;html=1;', value="&lt;image href=&#39;file:///c:/x&#39;/&gt;hi"))), "svg")[0].decode()
assert "http://x" not in evil and "onload" not in evil and "<image" not in evil and "hi" in evil

# ---- in a project: the chat describes, the app draws ----
TEX = "\\documentclass{article}\n\\usepackage{graphicx}\n\\begin{document}\n\\section{Method}\nWe fuse.\n\\end{document}\n"
pid = f"20990110-{uuid.uuid4().int % 1000000:06d}-{uuid.uuid4().hex[:8]}"
run = os.path.join(config.RUNS_DIR, pid)
os.makedirs(os.path.join(run, "paper", "figures"))
with open(os.path.join(run, "paper", "main.tex"), "w", encoding="utf-8", newline="\n") as f:
    f.write(TEX)
workspace.load_state(run, "main.tex")
SEEN: list[str] = []
FIG = "\\begin{figure}[t]\n\\centering\n\\includegraphics{figures/method.pdf}\n\\caption{Our method.}\n\\label{fig:method}\n\\end{figure}"


def reply(text):
    def stream(self, model, system, prompt, *a, **k):
        SEEN.append(prompt)
        return text
    llm.LLM.stream_chat = stream


def ask(message):
    r = c.post(f"/api/projects/{pid}/chat", json={"message": message, "model": "ollama/fake:1b"})
    assert r.status_code == 200, r.text
    return r.json()


llm.supports_tools = lambda model: False
reply("Here it is.\n\nfigures/method.diagram.json\n<<<<<<< SEARCH\n=======\n" + json.dumps(SPECS["chain"]) + "\n>>>>>>> REPLACE\n\nmain.tex\n<<<<<<< SEARCH\nWe fuse.\n=======\nWe fuse.\n"
      + FIG + "\n>>>>>>> REPLACE\n")
d = ask("Draw a diagram of our method")
paths = [f["path"] for f in d["files"]]
assert "figures/method.drawio" in paths and "figures/method.diagram.json" not in paths, paths
assert "mxCell" not in d["messages"][-1]["diff"]["text"] and "figures/method.drawio (new file)" in d["messages"][-1]["diff"]["text"]
assert "--- DIAGRAMS ---" in SEEN[0] and d["messages"][-1]["version"] == d["version"]
drawio, pdf = (os.path.join(run, "paper", "figures", f"method.{x}") for x in ("drawio", "pdf"))
assert live.draw(run) == [] and live.is_drawn(pdf)


def data_of(path):
    with open(path, "rb") as f:
        return f.read()


first = os.path.getmtime(pdf), data_of(pdf)
assert live.draw(run) == [] and os.path.getmtime(pdf) == first[0], "drawn once"
assert "A" in PdfReader(pdf).pages[0].extract_text()

# another request doesn't carry the XML; one about the diagram does, and can change a label in place
reply("Fixed.\n\nfigures/method.drawio\n<<<<<<< SEARCH\nvalue=\"B\"\n=======\nvalue=\"Fuse\"\n>>>>>>> REPLACE\n")
ask("Fix the grammar of the introduction")
assert "mxGraphModel" not in SEEN[-1] and "--- DIAGRAMS ---" not in SEEN[-1]
reply("Nothing.")
ask("What does the diagram show?")
assert "mxGraphModel" in SEEN[-1]
assert live.draw(run) == [] and "Fuse" in PdfReader(pdf).pages[0].extract_text() and data_of(pdf) != first[1]
# a description that can't be drawn changes nothing and says why
reply("Here.\n\nfigures/bad.diagram.json\n<<<<<<< SEARCH\n=======\n{\"nodes\": []}\n>>>>>>> REPLACE\n")
d = ask("Draw a diagram of nothing")
assert "wasn't made" in d["messages"][-1]["text"] and not any("bad" in f["path"] for f in d["files"]), d["messages"][-1]["text"]

# the author's own PDF, exported from draw.io, is left alone; a broken file is a problem with its name
with open(pdf, "wb") as f:
    f.write(b"%PDF-1.4 mine")
assert live.draw(run) == [] and data_of(pdf) == b"%PDF-1.4 mine"
assert c.post(f"/api/projects/{pid}/new", json={"path": "figures/broken.drawio"}).status_code == 200
with open(os.path.join(run, "paper", "figures", "broken.drawio"), encoding="utf-8") as f:
    assert f.read() == diagrams.EMPTY
with open(os.path.join(run, "paper", "figures", "broken.drawio"), "w") as f:
    f.write("<mxfile>")
[p] = live.draw(run)
assert "broken.drawio can't be drawn" in p["what"] and p["file"] == "figures/broken.drawio"

# ---- the file view ----
view = c.post(f"/api/projects/{pid}/preview", json={"path": "figures/method.drawio"}).json()
assert view["kind"] == "diagram" and base64.b64decode(view["png"]).startswith(b"\x89PNG") and view["edit"] and view["notes"] == []
view = c.post(f"/api/projects/{pid}/preview", json={"path": "figures/method.drawio", "text": " "}).json()
assert view["png"] == "" and "empty" in view["notes"][0] and view["xml"] == diagrams.EMPTY
net.set_mode("offline")
assert c.post(f"/api/projects/{pid}/preview", json={"path": "figures/method.drawio"}).json()["edit"] is False
net.set_mode("cloud")

# ---- a model that works with tools gets the answer at once ----
from paperscriptor.workspace import agent  # noqa: E402

state = workspace.load_state(run)
ws = agent.Workspace(run, state, {"main.tex": TEX}, None, llm.Job("t", run))
said = ws.call("write_file", {"path": "figures/x.diagram.json", "content": json.dumps(SPECS["loop"])})
assert said.startswith("Drew figures/x.drawio") and "figures/x.drawio" in ws.files and "figures/x.diagram.json" not in ws.files, said
said = ws.call("write_file", {"path": "figures/y.diagram.json", "content": "{\"nodes\": [{\"id\": 1}]}"})
assert said.startswith("Error: ") and "needs an \"id\" and a \"label\"" in said and "figures/y.drawio" not in ws.files, said
# ---- the figure a diagram stands in decides its width, also when the model says something else ----
row = {"nodes": [{"id": str(i), "label": f"Step number {i}"} for i in range(6)], "edges": [{"from": str(i), "to": str(i + 1)} for i in range(5)], "direction": "right"}


def width_in(head: str, env: str, **more) -> tuple[str, list]:
    tex = f"{head}\n\\begin{{document}}\n\\begin{{{env}}}\n\\includegraphics{{figures/m.pdf}}\n\\caption{{x}}\n\\end{{{env}}}\n\\end{{document}}\n" if env else head
    files = {"main.tex": tex, "figures/m.diagram.json": json.dumps({**row, **more})}
    notes = live.described(files, {})
    return re.findall(r'<diagram [^>]*name="(\w+)"', files["figures/m.drawio"])[0], notes


TWO, ONE = "\\documentclass[twocolumn]{article}", "\\documentclass{article}"
assert width_in(TWO, "")[0] == "full" and "use figure*" in width_in(TWO, "")[1][0]          # not placed yet: the author hears about it
assert width_in(TWO, "figure") == width_in(TWO, "figure", width="full") == ("column", [])
assert width_in(TWO, "figure*") == width_in(TWO, "figure*", width="column") == ("full", [])
assert width_in(ONE, "figure") == width_in(ONE, "figure", width="full") == ("text", []) and width_in(ONE, "figure", width="column")[0] == "column"
# a real model marks the paper's own part inside its box: the same drawing as with the list
two = {"nodes": [{"id": "a", "label": "Encoder"}, {"id": "b", "label": "Gate"}], "edges": [{"from": "a", "to": "b"}]}
inside = {**two, "nodes": [two["nodes"][0], {**two["nodes"][1], "highlight": True}]}
assert diagrams.make(inside)[0] == diagrams.make({**two, "highlight": ["b"]})[0] != diagrams.make(two)[0]
print("ALL DIAGRAM TESTS PASSED")
