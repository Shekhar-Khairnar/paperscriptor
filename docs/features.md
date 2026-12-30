# Features

[Back to the README](../README.md)

- [Write a paper](#write-a-paper)
- [Check numbers against your results](#check-numbers-against-your-results)
- [Venue rules and issues](#venue-rules-and-issues)
- [Edit in the browser](#edit-in-the-browser)

## Write a paper

- **Point it at a folder** of notes, results and figures: documents are read, images become figures, and captions
  come from any file with "caption" in its name. Or add files one by one: Markdown, PDF, Word, CSV, JSON, LaTeX.
- Templates: ICLR 2025, CVPR 2025, Nature (Springer Nature), or **your own journal kit** (.zip / folder).
- **The template's format is kept by code, not by the model.** After every step the document class, packages, title
  layout and author block are put back from the template, and fonts, sizes and margins a model added are removed
  from the front matter and headings. The model writes only the title text, abstract, keywords and body. What was
  repaired, and what is still sample text, is listed in `TODO.md` and `format_check.json`.
- **Authors**: one per line, `Name; Affiliation; email`. They go into the template's own author commands (article
  style, IEEE, ACM, Springer LNCS, Springer Nature, Elsevier). ICML's author list has to be filled in by hand. Leave
  the box empty for a double-blind submission: the template's placeholder stays. On the command line: `--author`.
- In a journal kit, documentation files are not taken for the template, and class and style files in other folders
  of the kit are kept. The run log names the main file and the other candidates.
- **Writing guide**: pick a house style and the model follows it in every step and in the editor's chat: structure,
  citation use, wording, numbers. Built in: the Zhuang Liu Lab writing guide (adapted from
  [the lab's guide](https://github.com/zlab-princeton-internal/writing-guide)). Add your own by putting a `.md` file
  with the rules in the `guides` folder next to `runs`. A guide never outranks your own instructions, the venue's
  template, or the rule against inventing facts and citations. On the command line: `--guide zhuang-liu-lab`;
  `paperscriptor guides` lists them.
- **Instructions for the model**: tell every step how to treat your material before drafting starts, e.g. "the data
  is complete: use only what is there and placeholders for the rest" (one click fills that in). The outline, drafting,
  review, fact check and the editor's chat all follow it; placeholders appear as `[AUTHOR: …]` and go to `TODO.md`.
  On the command line: `--instructions "..."`.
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
  opposite sign, or another count (ten folds instead of five).
- **References are kept whole.** For every cited paper the project keeps what Semantic Scholar or OpenAlex
  returned: DOI and other identifiers, authors, year, venue, the full abstract (prompts get a shortened copy), where
  the abstract came from, and the date it was looked up (`references.json` in the project folder). Suggested titles
  that couldn't be verified are listed there with the reason. A venue the databases don't give stays unknown: the
  BibTeX entry becomes `@misc` instead of guessing arXiv.
- **Retracted papers are refused.** Crossref lists the notices of publishers and of Retraction Watch; a paper with a
  retraction doesn't get into the bibliography.
- **Careful mode** (`--careful`) has a second, different model approve each automatic edit first.

## Check numbers against your results

No model is used for these checks.

- **Results are kept as evidence.** Each CSV, TSV or JSON results file you give a run is saved as a fixed snapshot
  (with its SHA-256) in the project's `evidence/` folder, before prompts shorten it. Every value keeps its exact
  form and its place (row, column, line or JSON path). Import new results later and see which values changed, by
  what they measure (dataset, model, metric, split), not by row. Notes are kept as text you can quote exactly.
  Nothing in `evidence/` goes into the exported `.zip`.
- **Import experiment runs from W&B** (**Add runs** in the Evidence tab, or `paperscriptor evidence last runs`):
  local run folders (`wandb/run-*`), history tables and the API's runs export. You choose which checkpoint each
  value comes from (final, run summary, best validation score, or a step you name), and test results never choose
  it. Each seed stays its own value, never averaged. Before import you see each run, its checkpoint and what is
  missing or doubtful (no git commit, unfinished runs, the same step logged twice, metric names that disagree).
  Excluding or including a run needs a reason, which is kept with its values. The original files are kept, and a
  rerun can refresh the paper like any results file.
- **Check the paper against the results** (`paperscriptor verify`). Each measured number is matched by its
  context (model, dataset, split, metric) from the sentence, table header or caption, then compared at the
  precision shown; "82.0" under "F1 (%)" is read as 0.820. It finds swapped metrics, wrong signs and counts, validation values reported as test, wrong
  differences ("4%" vs "4 percentage points") and comparisons the results don't support ("outperforms"). In a
  parameter sweep, the setting ("a threshold of 0.5", or a τ column in a table) picks the result to compare with. When the
  context is unclear, it asks for review instead of guessing.
- **Is this difference real?** Results with one row per seed, fold or run are read as repeats of one experiment.
  "Outperforms" and "significantly" are then tested over the runs (a t-test, paired when both models have the same
  seeds) and the finding shows the difference, its 95% interval and the p-value. A difference that can be chance goes
  to review. A number that is the best run and not the mean is pointed out. With only a mean and a standard deviation
  (a `std` or `f1_std` column, or "81.5 ± 1.2" in the paper's own table), a difference below the spread is flagged.
- The same check refuses automatic fixes that would contradict your results, warns on chat edits that do, and runs
  on every finished paper (findings go to `TODO.md`).
- **Check the paper against itself**, even without a results file. Numbers in the abstract and text are compared with
  the paper's own tables and with each other; counts (enrolled and analyzed are kept apart), folds, training
  settings and dataset spellings must agree; "improves MAE from 2.7 to 3.1" and "outperforms all baselines" are
  checked against the metric's direction and the tables.
- **Evidence tab** in the editor: every number checked against your results, sorted into contradicted, needs review
  and verified, plus the places where the paper disagrees with itself ("Between parts", with links to the other
  places). Click one to jump to it in the source and see the result row it was compared with; apply the suggested
  value, link it to another result, or explain an exception. Saving checks the paper again; long papers are checked
  in the background, with a Stop button.
- **Add runs:** choose a W&B folder (only the config, summary, metadata and history files are sent, never logs or
  media), then pick what names each value, which checkpoint is reported and which runs are used, and see the first
  values before you import. Or read the runs from W&B itself (optional client; not in offline mode). Refresh on
  an imported set of runs takes the rerun's folder.
- **Columns:** check or change which column holds what in each results file. The editor shows how many values each
  choice reads before you save.
- **Refresh** a results file with a rerun's output:
  - every statement it affects is listed first, and numbers can be replaced one by one;
  - conclusions that no longer hold are flagged for you to rewrite (prose is never rewritten for you);
  - a copy with the new numbers is compiled first. New LaTeX errors or a lost PDF stop the refresh before anything
    is written, and a check that couldn't build the paper either way says so instead of reporting success;
  - if the paper or any results file changes while the refresh is open, nothing is written: refresh again;
  - one Undo puts back both the text and the old results, also after you reopen the project.
- **Export** a short report (Markdown or JSON) without file contents or local paths.

## Figures and tables from your results

A figure or table can be drawn straight from the checked results, so its numbers are never typed and a rerun can't
leave it behind. **New figure** in the Evidence tab shows a preview while you choose; the chat can add them too
("add a bar chart of F1 per model").

- **Charts:** bars, dots, lines (for example accuracy per epoch), single runs, heatmaps. Repeated seeds, folds or runs
  give the mean and a 95% confidence interval, and the caption says so. Three styles: clean, journal (serif), mono
  (grey, for print). The colours can be told apart with the common kinds of colour blindness.
- **Made for the page:** vector PDF at the exact column width (3.25 in, 5.5 in or 6.875 in), with embedded fonts and
  text in the paper's size.
- **Tables:** one or more measures, mean ± spread, the best value in bold. Values that the repeated runs can't tell
  apart are bold together.
- **One unit:** 0.92 (fraction) and 80 (percent) are drawn, averaged and ranked as 92% and 80%, and seconds go with
  milliseconds. Units that don't go together are refused with their names.
- **Which way is better** is read from the measure's name (F1: higher, error rate or latency: lower). When the name
  doesn't say it, nothing is bold and no claim is judged until you choose it under **Better** in the same panel. The
  choice counts for the whole project, also for claims such as "outperforms". The tables and captions that show the
  measure change with it in one version, and going back to an older version brings back its choice.
- **Captions:** your words are plain text, so `95% recall & precision` works as typed; LaTeX commands and `$math$`
  stay. The sentence the app adds ("Error bars are ...") follows the figure when you choose another chart, and your own
  words stay.
- **A rerun updates everything.** Refresh a results file, and the text, the tables and the figures change in one step
  and one Undo.

Each one is a small file in the project, so it has versions and the chat can change it:

```json
{"chart": "bar", "measure": "f1", "x": "model", "color": "dataset", "where": {"split": "test"}, "highlight": "Fusion"}
```

This is `figures/f1.figure.json`; the paper includes `figures/f1.pdf`, which is drawn before each compile. A table is
`tables/main.table.json`, which writes `tables/main.tex`:

```json
{"measures": ["f1", "recall"], "rows": "model", "columns": "dataset", "where": {"split": "test"}}
```

If you edit `tables/main.tex` by hand, the app leaves your version alone and says so in the Issues tab. Other settings:
`order`, `names` (labels), `percent`, `decimals`, `width`, `height`, `colors`, `labels`, `style`, and `vega` for
anything else that [Vega-Lite](https://vega.github.io/vega-lite/docs/) can do. Drawing works offline.

## Diagrams

Ask the chat for a drawing of your method, a pipeline or an architecture ("draw a diagram of our method and put it in
the method section"). The model only names the boxes, groups and arrows. The app places them, so boxes don't overlap
and arrows go around them, in the paper's column width and text size.

- **Easy to read.** The model is told to use few boxes and names of one to three words. The app sizes the text and
  the boxes (names are 8.7 pt in print when the diagram fits), and makes group names, the paper's own part and names
  above a detail bold. It tells you when a label is too long or the text gets too small. The file opens without a grid
  or a page view.
- **Icons and colors.** Boxes get a small line icon that fits their name (a document, a table, a network, a merge), and
  each kind of box has its own color. The model can choose another icon. If you want a plain diagram, ask for it
  without icons. The icons are part of the draw.io file, and each one moves with its box.
- **It is a draw.io file.** The diagram is saved as `figures/NAME.drawio`, and the paper includes `figures/NAME.pdf`,
  a vector drawing that the app makes before each compile.
- **Edit in draw.io** opens draw.io's own editor in a window. **Save & Exit** saves a new version and compiles the
  paper. The editor runs in your browser and is loaded from embed.diagrams.net, so it needs the internet.
- **The draw.io desktop app** works too, also offline. Open the file from the paper's folder
  (`runs/<id>/paper/figures/NAME.drawio`) and save it. The open editor shows the change within a few seconds;
  **Compile** puts it into the PDF. On another computer, download the file, change it and upload it again.
- **Your own draw.io files** work too: upload one to the project and include its PDF. Shapes that the app can't draw
  are named in the preview. If you export the PDF from draw.io yourself, the app leaves your PDF alone.

## Venue rules and issues

The **Issues** tab lists what stands between the paper and its submission. Each issue says what is wrong, where, and
how to fix it. It also names the cause: your setup (a missing font), the paper, a venue rule or the AI model.

- **Only the paper is checked as a paper.** The tab names the file it checked: the main file and the files it reads. The
  app tells supplements, reviews, replies to reviewers, cover letters and notes by what they say and by their names, and
  doesn't ask them for a title, an abstract or a venue's sections. If the main file is a supplement, the tab says so and
  offers the paper with one click.
- **Rules for CVPR 2025, ICLR 2025 and Nature are built in**: page limit, title and abstract length, caption place,
  required sections, fonts, changed margins, author names in a blind review. Open an issue to read the sentence of the
  author guidelines that it comes from. No model is used and nothing is sent.
- **The PDF is measured too.** Pages of main text, the font and size, and text or figures that cover the next column
  are read from the finished PDF, because some styles hide such faults from LaTeX's log.
- **Fix automatically**: figures and tables that are too wide, hidden characters, missing packages, changed margins,
  captions on the wrong side of a table. Each fix is compiled in a copy first and kept only when the PDF is no worse.
  All of them are one version, so you can go back.
- **Review or camera-ready**: one switch between the anonymous version for the reviewers and the one with author names.
- **Check the writing** asks a model to compare the text with the author guidelines. It uses the chat's model. A
  finding is shown only if its passage is in your paper and its rule is in the guidelines, word for word.
- **Another venue**: paste its author guidelines at the end of the tab. **Check the writing** then reads the rules from
  them. Their page count, fonts and lengths are checked by code after that.

Passing these checks doesn't replace the venue's own submission check.

## Check the sources

**Check the sources** in the Issues tab looks up every paper you cite, also the ones you added yourself.

- **Retracted, corrected or wrong.** Crossref says whether a paper was retracted, has a correction or an expression of
  concern, and whether its DOI leads to another paper. A paper that no database knows is named too.
- **Does the source say it?** A model compares each sentence that cites a paper with the paper's abstract: the abstract
  supports it, says something weaker, says the opposite, or is about something else. The verdict is kept only with the
  abstract's own words, copied exactly. Those words are shown next to your sentence.
- **Unclear stays unclear.** Many claims stand in the paper's body and not in its abstract. They are listed as "the
  abstract doesn't say", which is not an error: read the paper.
- A second check asks the model only about sentences and abstracts that changed.

"No notice found" means that Crossref lists none. It is not proof that a paper still stands.

## Find missing experiments

The Issues tab also lists the experiments a reviewer would ask for.

- **From your results, without a model:** a model that has no results on a dataset where the others do, a measure that
  one model lacks, too few seeds to tell a difference from chance, and results that the paper never mentions. Ablations
  ("w/o gate") are not expected on every dataset.
- **Find missing experiments** asks a model which claims no experiment backs up. It gives the claim in your own words,
  what to run, and whether that is an analysis, an evaluation or a training run. A claim it doesn't quote exactly is
  dropped.
- **Plan of the runs** saves the missing runs as rows in the layout of your own results file, with the values empty.
  Fill them in, add them to the file and refresh the results: what you ran leaves the list, or is marked "Results are in".
- **No time for the experiment?** One click asks the chat to reword the claim to what the paper shows today, or to name
  the gap as a limitation. **Not needed** takes an entry off the list.
- When the runs don't settle a comparison, the check says about how many runs would show a difference of that size.

## Answer the reviewers

Paste the reviews in the **Reviews** tab (or add them from a PDF, Word or text file). Each point becomes one entry, with
the reviewer's own words, your reply and its status.

- **No sentence gets lost.** The text is split into passages by code; the model only says which passages ask for
  something. The others are listed under "nothing to answer", and one click makes a point of any of them.
- **Write the reply** answers one point and, where the point asks for it, changes the paper. The change goes through the
  chat with all of its checks, so you see it, compile it and undo it there. You can tell the model what to say ("we
  disagree, see Table 2"), write replies yourself, or let it answer all open points.
- **Each reply is checked against the project:** a change that isn't in the paper (also when you undo it later), a number
  that no result gives, a new experiment without new results, a source that isn't in your bibliography.
- **What only you can give is named.** If a point needs an experiment or a decision, the reply says what is true today
  and the point is marked "Needs you".
- **The letter** is saved as Markdown (OpenReview) or LaTeX (journals), with the places that changed. **Copy** takes the
  answer to one reviewer, with its length in characters.

The reviews are confidential, so they are kept outside the paper's files and never go into the exported `.zip`.

## Edit in the browser

Works with any LaTeX project, including Overleaf downloads.

- **Format a paper in chat.** Try “Convert main.tex to the CVPR 2025 review format. Keep the results, figures
  and bibliography.” Chat can use the bundled CVPR 2025, ICLR 2025 and Nature templates and add missing style
  files when the main document adopts that format. For another venue or year, upload the venue's LaTeX files
  to the project and point chat to its template and guidelines. Check the diff, PDF, anonymity and page count
  before submitting.
- **Files pane**: right-click a file or folder (or use its ⋯ button) to open, rename, move, copy, download, delete or set
  the main file, and to create files and folders. Drag files and folders to move them; drop files from outside to
  upload them into a folder.
- **File previews.** Click a project file to open it. CSV and TSV open as tables, and JSON opens with indentation.
  **Source** lets you edit the original text. **Preview** shows your edits without saving them. TXT and Markdown
  open directly in the editor. Word (.docx) and PowerPoint (.pptx) show a read-only view of text, tables and
  supported images. Excel (.xlsx) lets you switch worksheets and shows formulas without running them.
  Table previews show up to 500 rows and 80 columns. Download the original for full Office layout or large files.
  These previews run locally. Add documents using **Files** to keep them in the project.
- **The chat works with tools** when a local model supports them in Ollama (gpt-oss, Qwen 4, Muse Glimmer): it reads,
  edits, moves and compiles a copy of the project step by step, sees each result, and the changes are saved at the
  end as one version. The "Done:" line is written by the app from what really happened. Other models, and cloud
  models, send their edits as text.
- **Visual mode**: read and type in the paper itself, not the code. Headings, citations (hover for the paper),
  math, figures and tables are shown as they will look; click a figure, table or equation to edit its LaTeX.
  Switch to Code any time (Alt+V).
- **Watch the AI edit**: the document scrolls to the passage being changed, strikes out the old text and types the
  new text. Afterwards every change stays highlighted with **Keep / Reject** until you have reviewed it. The changes
  the editor pass and fact check made while writing the paper are listed the same way. Rejecting a moved file moves it
  back; a new or moved file you edited since stays.
- **Chat edits are all or nothing.** An edit is compiled and, if needed, repaired in a copy (`build/draft` in the
  project's run folder) and written at the end as one version. Stop it and nothing has changed. If you save a file
  the edit touches while the reply is being written, the edit is not applied and you are told which file it was.
- Select text for quick requests (Rewrite, Shorten, More formal, Less AI-sounding, Add citation) or to leave a
  **comment**; "Ask AI to resolve" turns a comment into an edit. The edit changes the passage you selected, even
  when the same words appear elsewhere in the file.
- **Outline** of sections, figures and tables with words per section and the PDF's page count (and the venue's page
  limit); click to jump to the source and the PDF. **Compare** any two versions in readable text and bring back
  single parts.
- See every file; choose which `.tex` to compile (main paper or supplementary).
- Multi-file AI edits with diffs, **verified citations**, file attachments ("address these reviews").
- **Voice requests**: press the microphone in the chat and say what to change (a local Whisper model; see
  [configuration](configuration.md#voice-requests)).
- Safe edits: each AI edit is compiled; one that breaks the build gets one automatic fix or is undone. New numbers
  that aren't in your notes are flagged, and any single change can be undone on its own.
- CodeMirror editor, PDF.js preview that keeps your place, PDF ↔ source jumps (SyncTeX).
- Compiles past errors like Overleaf, with clickable error lines. Missing figures become placeholders. When a build
  produces no PDF, the editor says so and names the version of the PDF still on screen.
- Tectonic gets the fonts that common templates ask for from the app, so papers look as they do with MiKTeX or TeX Live:
  Times, Helvetica, Courier, Palatino, New Century Schoolbook, Bookman, Avant Garde and Zapf Chancery (TeX Gyre),
  Charter, Utopia, PT Sans, PT Sans Narrow, PT Serif, PT Mono and Inconsolata. The typewriter font of `txfonts` and
  `pxfonts` becomes Latin Modern Mono. Rarer ones (Bera, KP, CM Bright, DejaVu, Gentium) are still replaced.
  When LaTeX still replaces a missing font, the editor, the command line and the run log say which one.
- **The newest build wins.** Each compile works in a copy of its own, so a slow one can't replace the PDF of a newer
  version, also with two windows open. Text you save while a compile runs is compiled next.
- **What went wrong, and why.** After each compile PaperScriptor reads the whole LaTeX log and names each problem with
  its cause (your setup, the paper, the AI model or an online service), its line and how to fix it. LaTeX doesn't
  call it an error when a figure covers the next column, a reference shows ?? or a font is replaced; PaperScriptor
  reports all of these. A model call that fails says what to change too.
- **Figures and tables that fit.** Those that are wider than their column or taller than the page get the column's
  width, or span both columns (`figure*`, `table*`); long file names may break, and invisible characters are removed.
  It is tried on a copy and kept only when the PDF gets better. New papers get this at the end of writing; for other
  papers run `paperscriptor fix`. No model is used, and numbers and words never change.
- Every version of the whole project is saved with the results it used: restoring a version brings back both.
  A change cut short by a crash or power loss is rolled back the next time the project opens.
- **Export a `.zip`** for Overleaf any time. Figures and tables from your results are made again for it. When one can't
  be made, the export says which and why, and you choose whether to go on.
  Your own PDFs are included. What LaTeX makes is kept apart, in `runs/<id>/output/`: a build never replaces a figure, also
  one with the name of the paper, and compiled files stay out of the `.zip` unless a document includes one.
- **Unsaved text is saved when you leave a paper**, also with the browser's Back button. If it can't be saved, you are
  asked first.
