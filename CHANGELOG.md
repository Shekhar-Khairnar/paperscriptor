# Changelog

## Unreleased

- The Issues tab tells the paper from the other files of a project: supplements, reviews, replies to reviewers, cover
  letters, slides and notes. Only the paper is asked for a title, an abstract, sections and the venue's rules.
- The tab names the file it checked. When another file is open, it says what that file looks like and that the list isn't
  about it. When the main file is a supplement, it says so and offers the paper with one click.
- A new project no longer takes a supplement or a reply to reviewers as its main file when the paper is there too.
- The chat and **Check the writing** are told what each file looks like, so they don't report a missing title in your notes.
- The main file can no longer be renamed to something other than `.tex`, which made a text file the paper.
- An abstract under a heading (`\section*{Abstract}`) is recognized.
- **macOS and Linux:** `./run.sh` creates the environment, installs the app and starts it, like `run.bat` on Windows.
  If the environment can't be made, it is removed, so the next start begins again (#7).
- The editor reads `.bib` entries written with parentheses (`@article(...)`), so their citations show the author and
  year (#6).

## 2.1.0 (2026-12-25)

This version completes version 2. It looks for the problems that keep a paper from being submitted: format, venue
rules, figures, sources, missing experiments. It also draws figures from your results and helps you answer reviews.

### Issues and venue rules

- New **Issues** tab: every problem says what is wrong, where, and how to fix it, and names the cause (your setup,
  the paper, a venue rule or the AI model). Many have a **Fix** button.
- The rules of CVPR, ICLR and Nature are checked: page limit, margins, fonts, anonymity, required sections and more.
  Each rule quotes its sentence from the guidelines. Also as `paperscriptor check`.
- Figures and tables that are too wide or too tall are made to fit before the PDF is built, so they no longer run into
  the other column.

### Figures, tables and diagrams

- Figures and tables drawn from your results, with 95% intervals over repeated runs. A rerun updates the text, the
  tables and the figures in one step.
- Diagrams of a method or a pipeline from a chat request. They are draw.io files: **Edit in draw.io** opens them in
  the browser, and the paper follows. Boxes have icons and colors that fit what they are.

- Results in different units (0.92 and 80%) are compared in one unit, or refused when the units don't go together.
- Which value is the best follows the measure: a lower error rate wins. For a measure whose name doesn't say it,
  nothing is called the best until you choose. The choice and the tables it changes are one version.
- Captions can contain `%`, `&` and `_` as typed, and the sentence about error bars follows the chart you choose.
- The exported `.zip` always has the current figures and tables, also when the paper wasn't compiled.

### Is the claim true?

- A difference between two results is tested over your seeds, folds or runs, and a claim the runs can't support is
  listed.
- **Sources:** retracted and corrected papers are found with Crossref, and each sentence is compared with the abstract
  of the paper it cites.
- **Missing experiments:** gaps in the results and claims without an experiment, with a plan of the runs as rows for
  your results file. Also as `paperscriptor gaps`.
- A table row that the results file doesn't know is no longer compared with another model's result.
- Ablations are read as their own model: "Without the gate, fusion has an F1 of 0.803" is compared with the result of
  "fusion without gate", not with that of fusion.
- The settings of a parameter sweep ("a threshold of 0.5", a column of thresholds) are not checked as results. A
  number that could be a setting or a result is marked for review, not as contradicted.

### Reviews

- New **Reviews** tab: paste the reviews, and each point gets its reply and its change in the paper. A reply that
  claims a change, a number or an experiment that isn't there is flagged.
- The model that writes a reply is told which results are missing and which differences your runs settle.
- A reply that arrives after the reviews were cleared is never put under another reviewer's point, and one that
  arrives after you wrote your own or marked it done doesn't replace yours.

### Format

- The template's front matter (class, packages, title layout, authors) is kept by code after every writing step, so
  small local models can't break a venue's format. A format check lists what was repaired and what is left to you.
- New **Authors** box (`--author` on the command line), written in the template's own author commands.
- Journal kits: `sample-*.tex` files are accepted as the template, and class files in other folders are kept.

### PDF

- Papers compiled with Tectonic keep the fonts of their template, with bold, italics and small caps: the app brings
  Times, Helvetica, Courier, Palatino, Charter, Utopia, the PT fonts, Inconsolata and others. Papers compiled before
  need a new compile.
- A notice names the fonts LaTeX couldn't find and replaced.
- A slow compile of an older version never replaces the PDF of a newer one. Text saved while a compile runs is compiled
  next.
- The PDF pane stays in the app's own viewer after many compiles, and **Compile** is no longer cut off on laptop
  screens.

### Safer edits

- A chat edit is built, repaired and compiled in a copy, then saved all at once. Stopping it, or a repair that
  fails, leaves your files as they were. If you changed a file it touches in the meantime, nothing in the reply is
  applied and your text stays.
- The automatic LaTeX repair goes through the same checks as the edit: it can't remove `\documentclass` or
  `\end{document}`.
- **Reject** on a moved file moves it back. A new or moved file you edited since is never removed.
- **Bring back** restores the change you see, or says that the files changed since.
- Restoring a version after a rename that changed only upper and lower case no longer removes the file.
- An upload is saved completely or not at all, and so is every other change: saving, renaming, moving, copying and
  deleting. When the disk is full, the files and the version history stay as they were.
- The browser's Back and Forward save your text first, and ask when it can't be saved. Text you type while a save, a
  fix or a move is still running is kept too.
- An upload can't replace the main file with an incomplete one, and `MAIN.TEX` is the main file too on Windows.
- Saving a file that someone renamed or deleted meanwhile asks first, and keeps your draft. Text over 2 MB is refused
  instead of being left out of the history.
- Choosing another main file is a version of its own.

### References and cost

- A reference the chat writes itself is looked up first. It stays only when the paper is found, or when you gave the
  full reference; invented details of existing entries are put back.
- biblatex commands (`\autocite`, `\parencite`, `\textcite` and others) and `\nocite{*}` are recognized, so the
  entries they cite stay in the bibliography.
- Searches and reviews no longer start once the spending limit is reached.

## 2.0.0 (2026-12-15)

Version 2 checks the paper against your own results and runs fully on your computer when you want it to.

### Models

- The home page has two model sections. **Local** (the default) recommends Inkling 2 Mini, Qwen 4, Muse Glimmer
  and Gemma 4, and downloads the one you pick through Ollama. **Online** uses OpenRouter with the model ids you add.
- Type an Ollama name, or paste a Hugging Face model name or link, to download a model and use it.
- Network modes (offline, hybrid, cloud): offline mode makes sure nothing leaves your computer.

### Numbers checked against your results

- Import results files (CSV, TSV, JSON) and W&B run exports as evidence. Every number in the paper is matched to the
  result it reports; contradictions, unclear values and claims your data don't support are listed in the
  **Evidence** tab and by `paperscriptor verify`.
- The paper is also checked against itself: numbers that disagree between the abstract, the text and the tables.
- **Refresh** after a rerun: only the statements the new results change are updated, after a test compile, with one
  Undo for the text and the results together.
- Automatic fixes and chat edits that would contradict your results are stopped.

### Safety of your work

- Every version keeps the results it used, and restoring a version brings both back.
- A change cut short by a crash or power loss is rolled back the next time the project opens.
- Changes from the web app and the command line to the same project wait for each other.
- A compile check that couldn't build the paper says so; the editor names the version of the PDF on screen.
- A chat edit changes the passage you selected, even when the same words appear elsewhere.

### References

- Each project keeps a reference library with the full record of every cited paper and the titles that couldn't be
  verified. References without a known venue become `@misc` instead of guessing arXiv.

## 1.0.0 (2026-11-22)

First release: writes a LaTeX paper from your notes and results (outline, literature, sections, review, fact check)
and edits it in a browser editor with files, source, PDF and chat.
