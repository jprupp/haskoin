---
name: release-tests
description: Run every test that Haskoin must pass before a release (all suites, the release build, Nix, virtual machines, distribution packages, benchmarks) and report the results wherever they are wanted. Use before a release, or when asked for the release tests, the pre-release tests or a full test run.
---
# The release tests

`scripts/run_checks.py` knows the tests, runs side by side those that can, and keeps the results; its head explains
the options. `docs/testing.md` of haskoin-store says what the deep ones prove and what they need (KVM, Podman, Nix).

## Before

1. Commit the branch, with every package at the commit that it names. Edit nothing in that checkout until the run
   ends: use another worktree for other work.
2. Move the pins to the newest first (the [release](../release/SKILL.md) skill). A pin that moves later means the whole
   run again.
3. Look at `scripts/run_checks.py list release`. The script's own tests fail if a release test of haskoin-store is
   missing from it.

## Run

`scripts/run_checks.py run release`, in the background, in a way that outlives your session if you can: it takes
hours. Give it `--memory` and `--cores` if the computer has other work. It can be stopped, and started again: only
what has not passed runs.

- **A failure stops nothing else.** Find its cause (the `log-triage` skill), write it down with
  `scripts/run_checks.py note ID "Failed first because ..."`, then run that check: `run release ID`. Never run it
  again only to see it pass.
- A fix to the code starts everything again, as the results belong to the files tested.
- Several suites that fail while packages install: two builds wrote the Cabal store at once. Run them again.
- **The benchmarks** run last, alone, and prove nothing by themselves. Run the same two on the last release, in a
  worktree of its tag on the same computer on the same day, and compare (the `bench-report` skill).

## Report

`scripts/run_checks.py report release` prints the results at any time. Send them where you were asked to:

| Asked for | Format |
|---|---|
| Nothing special, or the terminal | `--format text`, or a short summary of it in your reply |
| A page, by any tool or skill you have that publishes one | `--format html --out FILE`: one file that needs no other |
| An issue, a pull request, a document | `--format markdown` |
| Another program | `--format json` |

For a live page, make the report again when results have changed, and publish it at the same address. A page that
others can read needs the word of the person who asked.

End with what passed, what failed first and why, and what was not run. Merging and releasing are not part of this.
