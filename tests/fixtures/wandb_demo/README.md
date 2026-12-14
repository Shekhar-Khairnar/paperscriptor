# Synthetic W&B export (test fixture)

Made-up numbers in the shape of a Weights & Biases export: three run folders
(`wandb/run-*/files/`: config, summary, metadata), their history exported with the public API
(`history.csv`, one row per logged step) and the API's runs export (`project.csv`, with a crashed run).

fusion seed 1 has its best validation F1 at step 100 (test F1 0.812) but its best test F1 at
step 200 (0.826), so the checkpoint rule decides which test value is reported.
Regenerate: see `tests/test_experiments.py`.
