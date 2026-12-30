---
name: merge-feature
description: Merge a finished feature branch of Haskoin onto master, squashed and tested, in this repository and every package it touches, and delete the branch. Use before anything is merged, squashed or pushed to a master, when the maintainer asks to merge a feature or finish a branch, or to bring a checkout up to master. The script does not merge haskoin-indexer or haskoin-wallet; not for a release to Hackage.
---
# Merge a feature

## Rules

- Squash each feature into one commit per repository.
- Merge to master only when every package passes its tests.

haskoin-indexer and haskoin-wallet do not hold back the others, and are merged apart: run their tests, squash onto
their master, sign and push, before the merge here names their commit. `scripts/merge_feature.py` does the rest, and
its head says what it guarantees. Do not squash, move submodules or push master by hand. Commits are
signed, as the [feature](../feature/SKILL.md) skill says. Pushing needs write access: without it, open a pull request
as `CONTRIBUTING.md` says.

1. **Commit everything** on the branch: first in each package touched, then here with their new commits
   (`git add repos/NAME`). The branch has the same name everywhere.
2. **Look:** `scripts/merge_feature.py plan BRANCH`, in the checkout that has the branch. Put right each problem that
   it names. If master has moved, rebase the branch on `origin/master` in that repository, then commit the new
   commits of the packages here.
3. **Run the checks:** `scripts/run_checks.py run merge`, with `--memory` and `--cores` if the computer has other work.
   It takes long: run it in the background, and edit nothing in the checkout until it ends. After a failure, find the
   cause (the `log-triage` skill), then run it again: only what has not passed runs. A change to the code tests
   everything again, by design.
4. **Write the messages:** in a folder outside the repository, one file for each name that `plan` lists. Say what the
   feature does and why, for someone who reads the history later. They are public.
5. **Push,** if the maintainer asked for the merge: `scripts/merge_feature.py push BRANCH --messages FOLDER`. If it
   stops half way, run it again. Do by hand what it lists as left to do.
6. **Another checkout** follows with `scripts/merge_feature.py sync FOLDER`. It never moves one with work in it.

Report what was merged, with the commit in each repository, and what is left to do.
