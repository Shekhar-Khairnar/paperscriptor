<div align="center">

# PaperScriptor

**Turn your notes and results into a LaTeX paper, then refine it by chatting with AI, all on your own machine.**

Built on Google Research's [PaperOrchestra](https://github.com/google-research/paper-orchestra) · Cloud models via [OpenRouter](https://openrouter.ai) or **local models via [Ollama](https://ollama.com)** · Web app + CLI · Apache-2.0

⭐ **If PaperScriptor helps you, please star the repo and [cite it](#citation).** ⭐

</div>

https://github.com/user-attachments/assets/e772b7b1-b608-4e2d-9f3e-b306376f2d78

<sub>Demo (2 minutes, made-up demo paper): from a study folder to a Nature-style paper, then chat edits in the editor.</sub>

![How PaperScriptor writes a paper: your materials go through six steps (outline, literature, sections, review, edit and fact check, package) to a LaTeX paper and PDF](docs/pipeline.png)

## Why PaperScriptor

| | |
|---|---|
| ✍️ **Writes the whole paper** | Outline → literature review → sections → AI review and revision → fact check, in your venue's LaTeX template. |
| 🔎 **Checked references** | Each suggested paper is looked up on Semantic Scholar / OpenAlex, and only titles that match a record found there go into your `.bib`. The check confirms that the paper exists; it does not confirm that the paper supports your sentence. |
| 💬 **Edit by chatting** | "Shorten the abstract", "address reviewer 2", "add citations here": it edits several files at once and shows the diff. |
| 📄 **A full LaTeX editor** | File tree, code editor, live PDF, double-click the PDF to jump to the source, versions and undo. |
| 🔒 **Private by design** | Runs on `127.0.0.1`. Use local models through Ollama, and **offline mode** makes sure nothing is sent to another computer. Or use cloud models at about **$0.10** per paper. |

![Write a paper: your notes on the left, live progress on the right](docs/screenshots/home.png)

![The editor: files, source, PDF and chat](docs/screenshots/editor.png)

![A chat edit that found two real papers, added them to the bibliography and cited them](docs/screenshots/chat-citations.png)

<sub>Screenshots use a made-up demo paper.</sub>

## Quick start

Requires **Python 3.10+**. An **[OpenRouter key](https://openrouter.ai/settings/keys)** is needed only for cloud
models; local models through Ollama need no key.

**Windows:** double-click **`run.bat`**. It installs everything, including a free LaTeX engine for PDFs, and opens
<http://127.0.0.1:8000>.

**Any OS:**

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e .
paperscriptor setup-latex    # Windows; on macOS/Linux install TeX Live or Tectonic instead
paperscriptor                # starts the web app
```

Paste your key into the page, or put it in `.env` (copy `.env.example`).

**Fully local (no API key):** install [Ollama](https://ollama.com), run `ollama pull qwen3:14b`, then type
`ollama/qwen3:14b` in the model boxes, or pass `--writer ollama/qwen3:14b`. `paperscriptor models` lists what you
have installed.

**Local models and offline mode are not the same thing.** A local model keeps the writing on your computer, but the
app can still use outside services: the reference check (Semantic Scholar, OpenAlex), web search, the model price
list and downloads. **Offline mode** turns all of them off and allows only models on this computer
(`OLLAMA_URL` must point to `127.0.0.1` or `localhost`). Choose it under Settings > Network, with
`paperscriptor --offline ...`, or with `PAPERSCRIPTOR_NETWORK=offline` in `.env`. Settings that need an outside
service are refused with an explanation; nothing falls back to the cloud. **Hybrid** mode allows only the services
you name, for example local models plus the reference check: `--network hybrid --allow literature`.
`paperscriptor network` shows what is sent where.

**Models from Hugging Face:** on the home page open "Run a model on this computer", paste a GGUF repo (for example
`bartowski/Inkling-2-Mini-GGUF`) and pick a build: the app marks the largest one that fits your GPU, downloads it
through Ollama and tests that it writes text. Or: `paperscriptor pull bartowski/Inkling-2-Mini-GGUF`. With a local
writer, Careful mode double-checks with the same local model, so nothing leaves your computer.

**Voice requests:** press the microphone in the chat and say what to change. Speech is turned into text by a local
Whisper model ([faster-whisper](https://github.com/SYSTRAN/faster-whisper)); the first press offers a one-time setup.
Set `WHISPER_MODEL` in `.env` to use a model you already have (a faster-whisper folder), otherwise a
`models/**/faster-whisper-large-v3` folder next to the app is used, or `large-v3` is downloaded once.

## Features

**Write**

- **Point it at a folder** of notes, results and figures: documents are read, images become figures, and captions
  come from any file with "caption" in its name. Or add files one by one: Markdown, PDF, Word, CSV, JSON, LaTeX.
- Templates: ICLR 2025, CVPR 2025, Nature (Springer Nature), or **your own journal kit** (.zip / folder).
- Tables use only your numbers. A revision is kept only if the AI reviewer's score doesn't drop and it keeps every
  figure, table and most of the text.
- Pick the **reasoning effort** (off, low, medium, high). Each model shows its price per 1M input and output tokens,
  and the run shows the tokens it used, so you can see what the model and the effort cost.
- An **editor pass** reads the whole paper and removes repeated caveats, adds headline results the text left out
  (including where your method loses) and references every figure and table.
- A **fact check** compares every claim with your notes and tones down what they don't support (overreaching
  conclusions, invented figure details, repeated caveats). What only you can provide goes into `TODO.md`.
- Automatic edits that add a number found nowhere in your notes (and not computable from them) are refused. So are
  edits that give a named measure a value your results give for a different measure (F1 and recall swapped), the
  opposite sign, or another count (ten folds instead of five). These checks are heuristics: they don't yet know the
  dataset, split or model a sentence is about.
  **Careful mode** (`--careful`) has a second, different model approve each automatic edit first.
- **Results are kept as evidence.** Each CSV, TSV or JSON results file you give a run is saved as a fixed snapshot
  (with its SHA-256) in the project's `evidence/` folder, before prompts shorten it. Every value keeps its exact
  form and its place (row, column, line or JSON path). Import new results later and see which values changed, by
  what they measure (dataset, model, metric, split), not by row. Notes are kept as text you can quote exactly.
  Nothing in `evidence/` goes into the exported `.zip`.
- **Check the paper against the results** (`paperscriptor verify`). Each measured number is matched by its
  context (model, dataset, split, metric) from the sentence, table header or caption, then compared at the
  precision shown. It finds swapped metrics, wrong signs and counts, validation values reported as test, wrong
  differences ("4%" vs "4 percentage points") and comparisons the results don't support ("outperforms"). When the
  context is unclear, it asks for review instead of guessing. No model is used. The same check refuses automatic
  fixes that would contradict your results, warns on chat edits that do, and runs on every finished paper (findings
  go to `TODO.md`).
- **Check the paper against itself**, even without a results file. Numbers in the abstract and text are compared with
  the paper's own tables and with each other; counts (enrolled and analyzed are kept apart), folds, training
  settings and dataset spellings must agree; "improves MAE from 2.7 to 3.1" and "outperforms all baselines" are
  checked against the metric's direction and the tables.

**Edit** (any LaTeX project, including Overleaf downloads)

- **Visual mode**: read and type in the paper itself, not the code. Headings, citations (hover for the paper),
  math, figures and tables are shown as they will look; click a figure, table or equation to edit its LaTeX.
  Switch to Code any time (Alt+V).
- **Watch the AI edit**: the document scrolls to the passage being changed, strikes out the old text and types the
  new text. Afterwards every change stays highlighted with **Keep / Reject** until you have reviewed it. The changes
  the editor pass and fact check made while writing the paper are listed the same way.
- Select text for quick requests (Rewrite, Shorten, More formal, Less AI-sounding, Add citation) or to leave a
  **comment**; "Ask AI to resolve" turns a comment into an edit.
- **Outline** of sections, figures and tables with words per section and the PDF's page count (and the venue's page
  limit); click to jump to the source and the PDF. **Compare** any two versions in readable text and bring back
  single parts.
- **Evidence** tab: every number checked against your results, sorted into contradicted, needs review and
  verified, plus the places where the paper disagrees with itself ("Between parts", with links to the other places). Click one to jump to it in the source and see the result row it was compared with; apply the
  suggested value, link it to another result, or explain an exception. Check or change which column holds what
  in each results file (Columns). **Refresh** a results file with a rerun's output: every statement it affects is
  listed first, numbers can be replaced one by one, conclusions that no longer hold are flagged for you to rewrite,
  a copy with the new numbers is compiled first (new LaTeX errors are shown before anything is written),
  and one Undo puts back both the text and the old results. Saving checks the paper again; long papers
  are checked in the background, with a Stop button. Export a
  short report (Markdown or JSON) without file contents or local paths.
- See every file; choose which `.tex` to compile (main paper or supplementary).
- Multi-file AI edits with diffs, **verified citations**, file attachments ("address these reviews").
- Safe edits: each AI edit is compiled; one that breaks the build gets one automatic fix or is undone. New numbers
  that aren't in your notes are flagged, and any single change can be undone on its own.
- CodeMirror editor, PDF.js preview that keeps your place, PDF ↔ source jumps (SyncTeX).
- Compiles past errors like Overleaf, with clickable error lines. Missing figures become placeholders.
- Every version of the whole project is saved. Export a `.zip` for Overleaf any time.

## Command line

```bash
paperscriptor write my_study_folder/ --template nature
paperscriptor write --idea notes.md --log results.csv --template iclr2025
paperscriptor write my_study_folder/ --reasoning low      # think less, pay less
paperscriptor write my_study_folder/ --careful            # a second model approves automatic edits
paperscriptor import my-overleaf-project.zip
paperscriptor ask last "Shorten the abstract to 150 words" --diff
paperscriptor ask last "Add citations for efficient attention" --file sections/intro.tex
paperscriptor ask last "Address these comments" --attach reviews.pdf
paperscriptor compile last --main supplementary.tex
paperscriptor undo last
paperscriptor export last -o paper.zip
paperscriptor ask last "Fix the grammar" --model ollama/qwen3:14b   # local model
paperscriptor --offline write my_study_folder/ --writer ollama/qwen3:14b --no-literature   # nothing leaves the computer
paperscriptor network                                                # what is sent where
paperscriptor evidence last import results.csv --mapping mapping.json --confirm   # keep results as evidence
paperscriptor evidence last import rerun.csv --name results.csv       # new results: shows what changed
paperscriptor evidence last refresh rerun.csv --name results.csv      # what new results change in the paper
paperscriptor evidence last apply r_1a2b3c4d5e --accept i1,i2         # write those numbers (undo RID: back)
paperscriptor evidence last show results.csv                          # every value and where it is
paperscriptor verify last                                             # check the paper's numbers against them
paperscriptor verify last --strict --format json                      # for scripts: exit code 1 on any finding
```

A mapping says which column holds the dataset, model, metric, split, aggregation, value and unit (an example is in
`tests/fixtures/evidence_demo/mapping.json`). Without one, PaperScriptor guesses and asks you to check it
(`evidence last preview results.csv`, or **Columns** beside the file in the editor's Evidence tab, which shows how
many values each choice reads before you save).

`paperscriptor --help` lists everything. Without installing, use `python -m paperscriptor ...`.

## How it works

1. **Outline agent:** plans sections, figures and literature searches.
2. **Literature agent:** suggests papers, verifies each one, builds `references.bib`, writes the Intro and Related Work.
3. **Section agent:** writes method, experiments and tables from your results.
4. **Review and refine:** an AI reviewer scores the draft; the writer revises; worse revisions are discarded.
5. **Edit and fact check:** a whole-paper editor pass, then a check of the paper against your notes in parts that
   tones down unsupported claims; writes `TODO.md`.
6. **Package:** strips unknown citations, compiles the PDF, zips the project.

In the editor, the model replies with small search-and-replace edits per file. PaperScriptor applies them, rejects
changes that would break the document, removes invented citation keys, saves a version and recompiles.

## Cost

| | `gpt-6-luna` (default writer) | `claude-sonnet-5.5` | `ollama/...` (local) |
|---|---|---|---|
| Full paper | ~$0.08 | ~$1.00–1.50 | free |
| Chat edit | ~$0.001 | ~$0.02 | free |

Paper search uses `inkling-2-small` by default. Higher reasoning effort means more output tokens and a higher cost;
`--reasoning none` is the cheapest.

Built-in limits keep costs predictable: at most **20 paper searches** (the most important first), web search
**off** by default (turn it on for newer papers, about $0.25 more), and a **$1 spending limit** per paper that
stops optional steps. All three can be changed in Settings or with `--max-searches`, `--web` and `--budget`.

Local models through Ollama cost nothing but need a capable machine. 14B+ models work best for writing; smaller
ones are fine for quick edits.

Web search adds about $0.50 per paper (optional). Reference checks are free.

## Privacy

Everything is stored in `runs/` on your machine. With cloud models your text goes to OpenRouter (and the model
you pick); with Ollama models on this computer it stays here. The reference check sends only paper titles to
Semantic Scholar and OpenAlex. API keys are never written to the run folder, its log or the exported `.zip`.

| Network mode | What is allowed |
|---|---|
| `cloud` (default) | Everything above, as in earlier versions |
| `hybrid` | Models on this computer, plus the services you name: `remote_models`, `literature`, `web_search`, `prices`, `downloads` |
| `offline` | Only models on this computer. No reference check, web search, price list, or downloads of models, tools or LaTeX packages (Tectonic uses only packages it downloaded before) |

Two things the modes can't control: MiKTeX can download missing LaTeX packages by itself (turn this off in MiKTeX
Console), and the editor page loads its code editor, PDF viewer and math fonts from cdnjs.cloudflare.com (no paper
data is sent, but without internet they don't load).

<details>
<summary><b>Configuration</b></summary>

Set in `.env`:

| Variable | Purpose |
|---|---|
| `OPENROUTER_API_KEY` | Your OpenRouter key |
| `SEMANTIC_SCHOLAR_API_KEY` | **Recommended.** Without it, reference checks share a busy public limit ([free key](https://www.semanticscholar.org/product/api)) |
| `OPENALEX_API_KEY` | **Recommended.** Raises the backup database's small free daily limit ([free key](https://openalex.org/settings/api)) |
| `OLLAMA_URL` | Local Ollama server (default `http://127.0.0.1:11434`) |
| `PAPERSCRIPTOR_NETWORK` | `offline`, `hybrid` or `cloud` (default `cloud`) |
| `PAPERSCRIPTOR_ALLOW` | Hybrid mode: the services to allow, comma-separated (`remote_models,literature,web_search,prices,downloads`) |
| `OLLAMA_NUM_CTX` | Largest context window for local models (default 32768) |
| `WHISPER_MODEL` | Voice requests: a faster-whisper model folder or name (default: found next to the app, else `large-v3`) |
| `PORT` | Web app port (default 8000) |
| `PAPERSCRIPTOR_HOME` | Where `runs/`, `tools/` and `.env` live (default: the repo folder) |

</details>

<details>
<summary><b>Project structure</b></summary>

```text
paperscriptor/
├── server.py          web app (FastAPI)
├── cli.py             command line
├── pipeline.py        paper-writing agents
├── llm.py             OpenRouter + Ollama client (streaming)
├── references.py      Semantic Scholar / OpenAlex checks, BibTeX
├── guards.py          number and measure checks, per-change undo
├── net.py             network modes (offline, hybrid, cloud)
├── evidence/          results snapshots (SQLite per project): parsing, mappings, diffs
├── verification/      claims in the LaTeX source checked against the evidence and each other
├── prompts.py         PaperOrchestra prompts
├── workspace/         editor: project.py · chat.py · build.py
├── latex.py           compiling, error parsing, LaTeX setup
├── synctex.py         PDF ↔ source jumps
├── ingest.py          PDF / Word / zip import
├── config.py          paths and settings
├── static/            index.html · css/app.css · js/app.js
└── templates/         iclr2025 · cvpr2025 · nature
tests/                 offline tests (fake model, fake LaTeX), fixtures/ (synthetic data)
```

Run the tests: `pip install -e ".[dev]"`, then `python tests/run_all.py`. Two checks run separately:
`python tests/smoke_package.py --install` builds the wheel and starts it from a new environment, and
`python tests/smoke_latex.py` compiles a tiny document with your LaTeX engine. GitHub Actions runs the tests on
Linux, Windows and macOS (`.github/workflows/ci.yml`).

</details>

## Citation

If PaperScriptor helps your work, please cite it, and star ⭐ the repo so others can find it.

```bibtex
@software{khairnar2026paperscriptor,
  author  = {Khairnar, Shekhar Madhav},
  title   = {PaperScriptor: a local web app and CLI for writing and editing LaTeX research papers with LLMs},
  year    = {2026},
  version = {1.0.0}
}
```

Please also cite **PaperOrchestra**, which this project builds on:

```bibtex
@article{song2026paperorchestra,
  title   = {PaperOrchestra: A Multi-Agent Framework for Automated AI Research Paper Writing},
  author  = {Song, Yiwen and Song, Yale and Pfister, Tomas and Yoon, Jinsung},
  journal = {arXiv preprint arXiv:2604.05018},
  year    = {2026}
}
```

## License

[Apache-2.0](LICENSE). See [NOTICE](NOTICE) for third-party parts:

- Prompts, ICLR/CVPR templates and pipeline design come from
  [google-research/paper-orchestra](https://github.com/google-research/paper-orchestra) (Apache-2.0). This project is
  not affiliated with Google.
- The Springer Nature class files are under LPPL 1.3c.

> **Note:** AI makes mistakes. Check every number and claim, and follow your venue's policy on AI-assisted writing.
