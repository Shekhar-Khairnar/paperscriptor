# Command line

[Back to the README](../README.md)

`paperscriptor --help` lists every command and option. Without installing, use `python -m paperscriptor ...`.
`paperscriptor` with no command starts the web app.

PROJECT can be `last` (the most recently changed paper), a full id from `paperscriptor list`, or its start or end
(for example the last 8 characters).

## Write and edit

```bash
paperscriptor write my_study_folder/ --template nature
paperscriptor write --idea notes.md --log results.csv --template iclr2025
paperscriptor write my_study_folder/ --template ieee_kit.zip --author "Ada Lovelace; Univ. of London; ada@example.org"
paperscriptor write my_study_folder/ --reasoning low      # think less, pay less
paperscriptor write my_study_folder/ --careful            # a second model approves automatic edits
paperscriptor import my-overleaf-project.zip
paperscriptor ask last "Shorten the abstract to 150 words" --diff
paperscriptor ask last "Add citations for efficient attention" --file sections/intro.tex
paperscriptor ask last "Address these comments" --attach reviews.pdf
paperscriptor reviews last add reviews.pdf              # read the reviews, one entry per point
paperscriptor reviews last answer 3 --say "we disagree, see Table 2"   # without a number: all open points
paperscriptor reviews last letter -o response.tex       # or .md for OpenReview
paperscriptor compile last --main supplementary.tex
paperscriptor check last                 # what is wrong with the paper and its venue's rules; exit code 1 if anything must be fixed
paperscriptor sources last               # are cited papers retracted, and do their abstracts say what the paper says?
paperscriptor sources last --no-model    # only retractions and wrong DOIs: no model, no cost
paperscriptor gaps last --plan plan/     # experiments the paper still needs, and the runs to do as rows for your results file
paperscriptor gaps last --no-model       # only what the results show: missing runs, seeds and measures
paperscriptor fix last                   # fix what needs no model: wide figures, hidden characters, missing packages, changed margins
paperscriptor undo last
paperscriptor restore last 4                                   # version 4: its text and its results
paperscriptor export last -o paper.zip   # figures and tables from the results are made again for it
paperscriptor export last --anyway       # also when one of them can't be made
```

`compile` first draws the figures and tables that come from your results (see [Features](features.md)).

`undo` and `restore` bring back the text and the results the version used. A version saved before versions kept
their results can only bring back its text: add `--text-only` to do that. If a change was cut short earlier (a
crash or power loss), the next command on the project rolls it back first and says so. While another command or
the web app is changing the project, a command waits up to a minute, then stops with a message.

## Local models and network modes

```bash
paperscriptor ask last "Fix the grammar" --model ollama/gemma4:12b  # local model
paperscriptor --offline write my_study_folder/ --writer ollama/gemma4:12b --no-literature  # your material stays on this computer
paperscriptor --network hybrid --allow literature write my_study_folder/ --writer ollama/gemma4:12b
paperscriptor network                                                # what is sent where
paperscriptor models                                                 # local models you have installed
paperscriptor pull bartowski/Inkling-2-Mini-GGUF                     # a local model from Hugging Face
paperscriptor pull qwen4:35b-a3b                                     # or from the Ollama library
```

See [configuration](configuration.md) for what each network mode allows.

## Results and checks

```bash
paperscriptor evidence last import results.csv --mapping mapping.json --confirm   # keep results as evidence
paperscriptor evidence last import rerun.csv --name results.csv       # new results: shows what changed
paperscriptor evidence last show results.csv                          # every value and where it is
paperscriptor evidence last better error_rate lower                   # or higher, neither, auto (what its name says)
paperscriptor verify last                                             # check the paper's numbers against them
paperscriptor verify last --strict --format json                      # for scripts: exit code 1 on any finding
```

A mapping says which column holds the dataset, model, metric, split, aggregation, value and unit (an example is in
`tests/fixtures/evidence_demo/mapping.json`). Without one, PaperScriptor guesses and asks you to check it
(`evidence last preview results.csv`, or **Columns** beside the file in the editor's Evidence tab).

### Experiment runs from W&B

```bash
paperscriptor evidence last runs wandb/ history.csv --preview         # runs, checkpoints and problems; saves nothing
paperscriptor evidence last runs wandb/ history.csv --profile runs.json   # import (kept as wandb_runs.json)
paperscriptor evidence last refresh wandb/ history.csv --name wandb_runs.json   # after a rerun
```

Or read the runs from W&B itself (`pip install ".[wandb]"`, then `wandb login`):

```bash
paperscriptor evidence last runs --wandb lab/toy --preview                 # all runs of entity/project
paperscriptor evidence last runs --wandb lab/toy --run-ids a1b2,c3d4 --profile runs.json
paperscriptor evidence last refresh --wandb lab/toy --name wandb_runs.json # after a rerun
```

The full history is read (not W&B's sampled one) and kept with the import like exported files. This sends your
W&B login and the project name to W&B, so it needs cloud mode or `--allow trackers` in hybrid mode; offline, it
is refused and nothing is sent. In the editor, **Add runs** has the same under "Read from W&B instead".

Give run folders (`wandb/run-*/files`: `config.yaml` or `config.json`, `wandb-summary.json`,
`wandb-metadata.json`), history tables with a `_step` column (CSV, JSON or JSON lines, with a `run_id` column when
there are several runs), or the API's runs export (`name`, `config`, `summary` columns). `--preview` prints the
settings it guessed; save them to a file, change them, and import with `--profile`:

```json
{"model": "config:model", "dataset": "config:dataset", "seed": "config:seed",
 "checkpoints": [{"rule": "best_validation", "metric": "val/f1", "direction": "max"}, {"rule": "final"}],
 "overrides": [{"run": "fus3jkl", "action": "include", "reason": "stopped after the last evaluation"}]}
```

- Fields come from `config:<key>`, `name`, `id` or `constant:<value>`.
- Checkpoint rules are `final`, `summary`, `best_validation` (on a validation metric only) and `step`
  (with `"step"`, and an optional `"reason"` that is shown with each value).
- Overrides `include`, `exclude` or `set` a field of one run; each needs a reason.
- Unfinished runs are left out unless you include them.

The refresh reads new exports with the same settings. The run id is kept as provenance only, so a rerun with a new
id still updates the same statements. Reading `config.yaml` works best with PyYAML installed; without it, nested
settings are skipped and named.

### Refresh results after a rerun

```bash
paperscriptor evidence last refresh rerun.csv --name results.csv      # what new results change in the paper
paperscriptor evidence last apply r_1a2b3c4d5e --accept i1,i2         # write those numbers and use the new results
paperscriptor evidence last apply r_1a2b3c4d5e --allow-errors         # write even if the new text adds LaTeX errors
paperscriptor evidence last cancel r_1a2b3c4d5e                       # drop it; nothing changes
paperscriptor evidence last undo r_1a2b3c4d5e                         # text and results back together
```

`refresh` changes nothing: it lists the replacements (ids `i1`, `i2`, ...) and the statements to rewrite yourself.
`apply` compiles a copy with the replacements first and stops if they add LaTeX errors or lose the PDF. It also
stops if the paper or any results file changed after `refresh`: run `refresh` again.
