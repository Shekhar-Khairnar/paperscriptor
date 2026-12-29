<div align="center">

# PaperScriptor

**Turn your notes and results into a LaTeX paper, then refine it by chatting with AI, all on your own machine.**

[Built on Google Research's PaperOrchestra](#built-on-paperorchestra) · Cloud models via [OpenRouter](https://openrouter.ai) or **local models via [Ollama](https://ollama.com)** · Web app + CLI · Apache-2.0

⭐ **If PaperScriptor helps you, please star the repo and [cite it](#citation).** ⭐

</div>

https://github.com/user-attachments/assets/e8db3af9-91ab-43f9-ab0c-be136373bf55

<sub>Version 2 demo (2 minutes, made-up data): add your files, fix the format, edit in the chat, find references and check every number.</sub>

![The number check: 15 numbers and claims agree with the results file, and "outperforms" is marked for review because five seeds are too few](docs/upload-f345be189642ec20.gif)

![How PaperScriptor writes a paper: your materials go through six steps (outline, literature, sections, review, edit and fact check, package) to a LaTeX paper and PDF](docs/pipeline.png)

## Built on PaperOrchestra

The writing pipeline is Google Research's [PaperOrchestra](https://github.com/google-research/paper-orchestra)
([paper](https://arxiv.org/abs/2604.05018)): its four agents write the paper, with their prompts used word for word.
PaperScriptor runs them on your own machine and adds what comes after a first draft.

| Step | Agent | From |
|---|---|---|
| 1 | Outline | PaperOrchestra |
| 2 | Literature review | PaperOrchestra, plus a check that every cited paper exists |
| 3 | Section writing | PaperOrchestra |
| 4 | Review and refinement | PaperOrchestra |
| 5 | Editor pass and fact check against your notes and results | PaperScriptor |
| 6 | LaTeX packaging and PDF | PaperScriptor |

**Added by PaperScriptor:** local models through Ollama, the fact and number checks, the LaTeX editor with chat
edits, versions and undo, your own standing instructions and a writing guide for every step, and the command line. The ICLR and CVPR
templates also come from PaperOrchestra. This project is not affiliated with Google.

## Why PaperScriptor

| | |
|---|---|
| ✍️ **Writes the whole paper** | Outline → literature review → sections → AI review and revision → fact check, in your venue's LaTeX template. |
| 🔎 **Checked references** | Each suggested paper is looked up on Semantic Scholar / OpenAlex, and only titles that match a record found there go into your `.bib`. Retracted papers are refused. A second check compares each sentence with the abstract of the paper it cites. |
| 🧮 **Numbers checked against your results** | Reported results are matched by what they measure to the row of your results file they come from; unclear ones go to you for review. Swapped metrics, wrong signs and claims the data don't support are flagged, and a rerun's results update only the statements they affect, with undo. No model is used. |
| 📊 **Figures and tables from your results** | Drawn at the column's width with 95% intervals over your seeds, and updated together with the text after a rerun. |
| 🧩 **Diagrams you can edit** | Ask for a drawing of your method. It is a draw.io file: change it in draw.io's editor, and the paper follows. |
| ✅ **Venue rules checked** | An Issues tab shows which rules of CVPR, ICLR or Nature the paper breaks, where, and how to fix each one. Many are fixed with one click. |
| 📐 **Follows a writing guide** | Pick a house style and every step keeps to it: structure, citation use, wording, numbers. Built in: a guide adapted from [Zhuang Liu's lab at Princeton](https://github.com/zlab-princeton-internal/writing-guide). Add your own as a `.md` file. |
| 🧪 **Finds missing experiments** | Lists gaps in your results and claims that no experiment backs up, and plans the runs as rows for your results file. |
| 🗣️ **Answers reviewers** | Each point gets its reply and its change in the paper. A reply that claims a change, a number or an experiment that isn't there is flagged. |
| 💬 **Edit by chatting** | "Shorten the abstract", "address reviewer 2", "add citations here": it edits several files at once and shows the diff. |
| 📄 **A full LaTeX editor** | File tree, code editor, live PDF, double-click the PDF to jump to the source, versions and undo. |
| 🔒 **Private by design** | Runs on `127.0.0.1`. Use local models through Ollama, and **offline mode** keeps your paper, notes and results on this computer (the page still loads its editor scripts and fonts from public servers). Or use cloud models at about **$0.10** per paper. |

<details>
<summary><b>Screenshots</b> (home page, editor, issues, evidence, figures, diagrams, chat edit)</summary>
<br>

**Write a paper.** Local models are recommended on a fresh install; progress shows on the right.

![The home page: materials and models on the left, progress on the right](docs/screenshots/home.png)

**The editor.** Files, source, PDF and chat.

![The editor: files, source, PDF and chat](docs/screenshots/editor.png)

**Evidence.** After a results refresh: numbers updated, one contradicted claim and one unclear value listed for review.

![The Evidence tab after a results refresh](docs/screenshots/evidence.png)

**Issues.** What keeps the paper from being submitted, with the cause and the fix, and the experiments that are missing.

![The Issues tab: a figure that covers the other column, and a missing experiment](docs/screenshots/issues.png)

**A figure from the results.** Drawn from the checked numbers, with 95% intervals over five seeds.

![A bar chart of F1 per model and dataset, ready to add to the paper](docs/screenshots/figure.png)

**A diagram.** A draw.io file on the left, the same drawing in the paper on the right.

![A diagram of a method in the editor and in the PDF](docs/screenshots/diagram.png)

**Chat edit.** It found two real papers, added them to the bibliography and cited them.

![A chat edit that added and cited two verified papers](docs/screenshots/chat-citations.png)

<sub>Screenshots use a made-up demo paper.</sub>

</details>

## Quick start

Requires **Python 3.10+**. An **[OpenRouter key](https://openrouter.ai/settings/keys)** is needed only for cloud
models; local models through Ollama need no key.

**Windows:** double-click **`run.bat`**. It installs everything, including a free LaTeX engine for PDFs, and opens
<http://127.0.0.1:8000>.

**macOS and Linux:** run `./run.sh` from the project folder. It creates a local
environment, installs dependencies and starts the web app. For PDF previews,
install TeX Live or Tectonic if the launcher reports a missing LaTeX engine.

**Any OS:**

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e .
paperscriptor setup-latex    # Windows; on macOS/Linux install TeX Live or Tectonic instead
paperscriptor                # starts the web app
```

The **Models** card on the home page has two sections:

- **Local · this computer** (the default): install and start [Ollama](https://ollama.com). The list recommends
  **Inkling 2 Mini**, **Qwen 4**, **Muse Glimmer** and **Gemma 4**; one click downloads the one you pick. For another
  model, type its Ollama name or paste a Hugging Face model name or link (a GGUF repo, e.g.
  `unsloth/gemma-4-12b-it-GGUF`) under *Add a model by name*: it is downloaded if needed and used.
  Add `--offline` (or Settings > Network) to keep your paper on your computer; the page itself
  still [loads its scripts and fonts](docs/configuration.md#privacy-and-network-modes) from the internet.
- **Online · OpenRouter**: paste your key into the page (or put it in `.env`, copied from `.env.example`), then add
  any [OpenRouter](https://openrouter.ai/models) model id by name, e.g. `openai/gpt-oss-120b`.

### New to Python? (Windows)

1. Install Python 3.10 or newer from python.org. In the installer, tick "Add python.exe to PATH".
2. On this page, open Releases and download "Source code (zip)". Unzip it.
3. Double-click `run.bat`. The first start takes longer because it downloads the app's parts and a LaTeX engine.
4. Your browser opens the app. Pick a local model (install Ollama first) or paste an OpenRouter key.
5. To open a paper you already have, choose "Open a LaTeX project (.zip)".

## Documentation

| | |
|---|---|
| [Features](docs/features.md) | Writing, checking numbers against your results, the editor |
| [Command line](docs/cli.md) | Every command, with examples |
| [Configuration](docs/configuration.md) | Local models, privacy and network modes, voice, costs, `.env` |
| [How it works and development](docs/development.md) | The pipeline, project structure, tests |
| [Changelog](CHANGELOG.md) | What's new in version 2 |

## Cost and privacy

A full paper costs about **$0.08** with the default cloud writer (`gpt-6-luna`), a chat edit about $0.001, and local
models are free. Web search is off by default and each paper has a $1 spending limit
([details](docs/configuration.md#costs-and-limits)).

Everything is stored in `runs/` on your machine. With cloud models your text goes to OpenRouter and the model you
pick; the reference check sends only paper titles and DOIs. API keys are never written to a run, its log or the exported
`.zip`. **Offline mode** allows only models on this computer
([network modes](docs/configuration.md#privacy-and-network-modes)).

## Citation

If PaperScriptor helps your work, please cite it, and star ⭐ the repo so others can find it.

```bibtex
@software{khairnar2026paperscriptor,
  author  = {Khairnar, Shekhar Madhav},
  title   = {PaperScriptor: a local web app and CLI for writing and editing LaTeX research papers with LLMs},
  year    = {2026},
  version = {2.1.0}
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
  [google-research/paper-orchestra](https://github.com/google-research/paper-orchestra) (Apache-2.0); see
  [Built on PaperOrchestra](#built-on-paperorchestra). This project is not affiliated with Google.
- The Springer Nature class files are under LPPL 1.3c.

> **Note:** AI makes mistakes. Check every number and claim, and follow your venue's policy on AI-assisted writing.
