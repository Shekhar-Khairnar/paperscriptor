# Contributing

Bug reports, fixes and new venue rules are welcome.

## Report a bug

Open an issue with your system, the version (2.1.0 or newer), what you did and what you saw. If the number check is wrong, add the sentence and the few rows of the results file it was compared with. Please replace unpublished numbers with made-up ones.

## Change the code

1. Fork the repo and create a branch.
2. Install the development version and run the tests. They work offline and cost nothing:

        pip install -e ".[dev]"
        python tests/run_all.py

3. Add a test that fails without your change.
4. Open a pull request that does one thing, and say what a user will notice.

The code supports Python 3.10 and newer on Windows, macOS and Linux. docs/development.md explains how the parts fit together.

## Good places to start

Issues labelled "good first issue" are small and name the file to change.

By contributing, you agree that your work is licensed under Apache-2.0.
