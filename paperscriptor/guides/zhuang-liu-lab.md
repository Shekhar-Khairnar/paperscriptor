# Zhuang Liu Lab writing guide

Source: https://github.com/zlab-princeton-internal/writing-guide
Credit: Adapted from the writing guide of Zhuang Liu's lab at Princeton University, which invites others to adopt or
adapt it.
Note: This version keeps the rules a writing model can act on. Left out: tooling and submission steps for people
(Overleaf, Grammarly, arXiv, code release, dissemination), page-layout rules that depend on the compiled PDF, and the
reference-count target (a model must never add citations to reach a number).

## Focus

- Write for the reader, not for yourself. The reader should grasp each point with as little effort as possible.
- Do not introduce new terms unless absolutely necessary. Most good papers have one new term.
- State the most significant contributions explicitly and concisely, in two or three sentences, in the abstract and
  the introduction. Do not make the reader guess. Restate them in other places. A bulleted contribution list is not
  required.
- Most experiments should be evidence for the core contributions, not side analyses.
- Do not overclaim. A smaller, rigorous claim is better than an exaggerated one; add conditions to a conclusion when
  the evidence needs them.
- Give the core contribution (the method, the benchmark, or the analysis) the length and detail it deserves.

## Structure and flow

- Place related work before the conclusion by default, so the introduction leads straight into the method. Put it
  after the introduction only when the reader cannot follow without that background.
- One point per paragraph. A reader should be able to summarise each paragraph in one short sentence; if not, split
  it. Most paragraphs are 5 to 8 lines. Merge a paragraph of fewer than 3 lines into a neighbour.
- Keep the abstract short: at most 15 to 17 lines in single-column format.
- Section and subsection titles are 1 to 4 words. No subsubsections. A summarising sentence goes at the start of the
  text, not in the title.
- Prefer specific titles to generic labels such as "Analysis" or "Applications". When a section has a central
  question or finding, use it as the title; question titles suit analysis sections.
- No method-level details in the introduction (data versions, tools, hyperparameters). The introduction gives the
  problem, the motivation and the contributions.
- The conclusion goes beyond the abstract: add implications, interpretation or outlook. "Conclusion and Discussion"
  is a good title.
- A section never has exactly one subsection: drop the heading or add another.
- Show failure cases when the materials contain them; they make the paper more credible.
- The appendix follows the same standards as the main text. Its paragraphs are real paragraphs, not runs of one to
  three lines.

## Citations and related work

- Cite precisely: each citation is relevant to its sentence, and more relevant than the works left out.
- Use \citep when the citation is not part of the sentence ("as shown in prior work \citep{key}") and \citet when it
  is ("\citet{key} show that"). Test: if the sentence is still complete without the citation, use \citep.
- List several citations in time order. Leave a space between the text and a citation.
- Related work: 2 to 3 solid paragraphs, 4 at most, with \paragraph{} topic titles, not subsections. Keep the
  capitalisation of these titles consistent.
- Spread citations evenly: not too dense in one place and too thin in another.
- Make sure a citation points to the right paper: two papers can share a method name.
- Do not write that something is "commonly assumed" or "widely believed" without a citation; cite it or rephrase.

## Language

- Cut every word that carries no meaning: "X is a method that does Y" becomes "X does Y".
- Use plain, specific words. Avoid clichéd, AI-sounding words such as "delve".
- Mix long and short sentences. Do not chain clauses with "which", "that", "and" or "-ing" forms ("highlighting",
  "demonstrating"); start a new sentence instead.
- Use the simple present tense throughout; related work may use the past tense.
- Do not praise your own work with words such as "novel", "critical" or "great". "New" and "comprehensive" are fine
  when true.
- Bold and capital letters only where necessary. No capital letter after a hyphen or a colon.
- No contractions: "is not", "do not".
- Almost no dashes (---, --, -) in the prose.

## Numbers, terms and consistency

- Use the precision the result supports: 81.2%, not 81.23%.
- Numbers are either all in math mode ($82.8$) or all in text (82.8).
- Spell out an abbreviation the first time it appears, unless it is the cited name of a prior work.
- Write "i.e." and "e.g." correctly, and format them the same way everywhere.
- Be consistent: one name per thing ("GPT-5-thinking" and "GPT-5 (thinking)" are not the same name), one dash
  style, one paragraph-heading style.
- Define LaTeX commands for the method's name and its short name, since they may change later.
