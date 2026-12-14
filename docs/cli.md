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
paperscriptor write my_study_folder/ --reasoning low      # think less, pay less
paperscriptor write my_study_folder/ --careful            # a second model approves automatic edits
paperscriptor import my-overleaf-project.zip
paperscriptor ask last "Shorten the abstract to 150 words" --diff
paperscriptor ask last "Add citations for efficient attention" --file sections/intro.tex
paperscriptor ask last "Address these comments" --attach reviews.pdf
paperscriptor compile last --main supplementary.tex
paperscriptor undo last
paperscriptor export last -o paper.zip
```

## Local models and network modes

```bash
paperscriptor ask last "Fix the grammar" --model ollama/qwen3:14b   # local model
paperscriptor --offline write my_study_folder/ --writer ollama/qwen3:14b --no-literature   # nothing leaves the computer
paperscriptor --network hybrid --allow literature write my_study_folder/ --writer ollama/qwen3:14b
paperscriptor network                                                # what is sent where
paperscriptor models                                                 # local models you have installed
paperscriptor pull bartowski/Inkling-2-Mini-GGUF                     # a local model from Hugging Face
```

See [configuration](configuration.md) for what each network mode allows.

## Results and checks

```bash
paperscriptor evidence last import results.csv --mapping mapping.json --confirm   # keep results as evidence
paperscriptor evidence last import rerun.csv --name results.csv       # new results: shows what changed
paperscriptor evidence last show results.csv                          # every value and where it is
paperscriptor verify last                                             # check the paper's numbers against them
paperscriptor verify last --strict --format json                      # for scripts: exit code 1 on any finding
```

A mapping says which column holds the dataset, model, metric, split, aggregation, value and unit (an example is in
`tests/fixtures/evidence_demo/mapping.json`). Without one, PaperScriptor guesses and asks you to check it
(`evidence last preview results.csv`, or **Columns** beside the file in the editor's Evidence tab).

### Refresh results after a rerun

```bash
paperscriptor evidence last refresh rerun.csv --name results.csv      # what new results change in the paper
paperscriptor evidence last apply r_1a2b3c4d5e --accept i1,i2         # write those numbers and use the new results
paperscriptor evidence last apply r_1a2b3c4d5e --allow-errors         # write even if the new text adds LaTeX errors
paperscriptor evidence last cancel r_1a2b3c4d5e                       # drop it; nothing changes
paperscriptor evidence last undo r_1a2b3c4d5e                         # text and results back together
```

`refresh` changes nothing: it lists the replacements (ids `i1`, `i2`, ...) and the statements to rewrite yourself.
`apply` compiles a copy with the replacements first and stops if they add LaTeX errors.
