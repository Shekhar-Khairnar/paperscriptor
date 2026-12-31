# How it works and development

[Back to the README](../README.md)

## The writing pipeline

1. **Outline agent:** plans sections, figures and literature searches.
2. **Literature agent:** suggests papers, verifies each one, builds `references.bib`, writes the Intro and Related Work.
3. **Section agent:** writes method, experiments and tables from your results.
4. **Review and refine:** an AI reviewer scores the draft; the writer revises; worse revisions are discarded.
5. **Edit and fact check:** a whole-paper editor pass, then a check of the paper against your notes in parts that
   tones down unsupported claims; writes `TODO.md`.
6. **Package:** strips unknown citations, makes figures and tables that are too wide or too tall fit, compiles the PDF
   and zips the project. When the project has results files, the finished paper is checked against them.
   Contradictions, parts that disagree with each other and differences that may be chance are added to `TODO.md`.

After every writing step, code (not the model) puts back the template's front matter: class, packages, title layout and
authors.

The pipeline design, the prompts and the ICLR/CVPR templates come from Google Research's
[PaperOrchestra](https://github.com/google-research/paper-orchestra).

In the editor, the model replies with small search-and-replace edits per file. PaperScriptor applies them to a copy,
rejects changes that would break the document, takes out references that are neither verified nor yours, removes
invented citation keys and compiles the copy. A LaTeX error gets one repair, which goes through the same checks. Then
everything is written at once, with a journal that rolls it back if it is interrupted, and saved as a version.

Every compile works in a numbered copy of the project. Its PDF is shown only when no build that started later was
finished before it.

## Project structure

```text
paperscriptor/
├── server.py          web app (FastAPI)
├── cli.py             command line
├── pipeline.py        paper-writing agents
├── llm.py             OpenRouter + Ollama client (streaming)
├── references.py      Semantic Scholar / OpenAlex checks, BibTeX
├── crossref.py        retractions, corrections and wrong DOIs
├── citations.py       citation commands and .bib entries: one parser for all steps
├── guards.py          number and measure checks, per-change undo
├── diagnosis.py       what went wrong, and whose fault it is (setup, paper, model)
├── filekind.py        tells the paper from supplements, reviews, replies, letters and notes
├── frontmatter.py     keeps the template's front matter
├── fit.py             makes wide or tall figures and tables fit
├── venues.py          the venues' rules, each with its sentence from the guidelines
├── pagecheck.py       pages, fonts and overhangs in the PDF (pdfmeasure.py reads it)
├── charts.py          figures from the results: Vega-Lite, drawn by vl-convert
├── tables.py          LaTeX tables from the results
├── diagrams.py        diagrams: layout, draw.io files and their drawing
├── net.py             network modes (offline, hybrid, cloud)
├── locking.py         one change to a project at a time (journal.py rolls back one that was interrupted)
├── evidence/          results snapshots (SQLite per project): parsing, mappings, diffs, units and which value is better
├── verification/      claims in the LaTeX source checked against the evidence and each other; results refresh
├── prompts.py         PaperOrchestra prompts
├── workspace/         editor: project.py · chat.py · refcheck.py · build.py · issues.py · live.py · reviews.py
│                      sources.py · gaps.py · agent.py (local models edit step by step)
│                      merge.py · presence.py · preview.py · venue.py
├── latex.py           compiling, error parsing, LaTeX setup (setup_latex.py)
├── synctex.py         PDF ↔ source jumps
├── ingest.py          PDF / Word / zip import
├── voice.py           speech to text for the chat
├── sharing.py         sharing the editor with other people
├── writing_guides.py  the writing guides (guides/)
├── config.py          paths and settings
├── fonts/             template fonts for Tectonic, their definitions (tu*.fd) and licences
├── static/            index.html · css/app.css · js/ (app.js, visual.js)
└── templates/         iclr2025 · cvpr2025 · nature
tests/                 offline tests (fake model, fake LaTeX), fixtures/ (synthetic data)
```

## Tests

```bash
pip install -e ".[dev]"
python tests/run_all.py                    # offline: fake model, fake LaTeX, no API spend
python tests/smoke_package.py --install    # builds the wheel and starts it from a new environment
python tests/smoke_latex.py                # compiles a tiny document with your LaTeX engine
python tests/smoke_latex.py --tectonic     # the same with Tectonic, plus every font in paperscriptor/fonts
python tests/strict_latex.py               # venue formats and papers broken on purpose (--tectonic for Tectonic)
```

`strict_latex.py` measures the PDFs. A draft that breaks a venue's format must come out letter by letter like the
untouched template, with the font, sizes, margins, columns and line spacing of the venue's rules. Then it compiles
papers with one fault each (a figure too wide for its column, a missing font, a damaged picture) and checks that the
app names that fault and no other, with its cause and line. Faults that the app doesn't name yet go in `GAPS`. Next,
the app repairs the faults it can repair, and the new PDF is measured again. Last, the Issues list must name the rule
that a paper breaks, and nothing for papers that keep the rules.

GitHub Actions runs the tests on Linux and Windows with Python 3.10 and 3.13 and on macOS with 3.13, plus pyflakes,
and Ruff and mypy on the newer modules (`.github/workflows/ci.yml`).
