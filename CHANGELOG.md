# Changelog

## Unreleased

- The template's front matter (class, packages, title layout, authors) is kept by code after every writing step, so
  small local models can't break a venue's format. A format check lists what was repaired and what is left to you.
- New **Authors** box (`--author` on the command line), written in the template's own author commands.
- Journal kits: `sample-*.tex` files are accepted as the template, and class files in other folders are kept.

### PDF

- Papers compiled with Tectonic keep the fonts of their template, with bold, italics and small caps: the app brings
  Times, Helvetica, Courier, Palatino, Charter, Utopia, the PT fonts, Inconsolata and others. Papers compiled before
  need a new compile.
- A notice names the fonts LaTeX couldn't find and replaced.

### Safer edits

- A chat edit is built, repaired and compiled in a copy, then saved all at once. Stopping it, or a repair that
  fails, leaves your files as they were. If you changed a file it touches in the meantime, nothing in the reply is
  applied and your text stays.
- The automatic LaTeX repair goes through the same checks as the edit: it can't remove `\documentclass` or
  `\end{document}`.
- **Reject** on a moved file moves it back. A new or moved file you edited since is never removed.
- **Bring back** restores the change you see, or says that the files changed since.
- Restoring a version after a rename that changed only upper and lower case no longer removes the file.
- An upload is saved completely or not at all.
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
