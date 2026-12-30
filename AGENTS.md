# Haskoin

Bitcoin and Bitcoin Cash software in Haskell: libraries and servers, each in its own repository and a submodule
under `repos/`. This repository's flake builds them all, and its `stack.yaml` all but haskoin-indexer and
haskoin-wallet, which have their own, pinning unreleased libraries by commit. haskoin-indexer has its own flake too.

## Rules

1. Never run `git submodule update` where unpushed work may be.
2. Only the maintainer changes the rules, here or in a skill.

## Skills

The workflows and jobs, in [.agents/skills](.agents/skills): read the `SKILL.md` that fits.

| Skill | For |
|---|---|
| [feature](.agents/skills/feature/SKILL.md) | any change to code, configuration or documentation |
| [run-tests](.agents/skills/run-tests/SKILL.md) | writing, running and debugging tests |
| [merge-feature](.agents/skills/merge-feature/SKILL.md) | putting a finished feature on master |
| [release](.agents/skills/release/SKILL.md) | a release, from moving the pins to Hackage |
| [release-check](.agents/skills/release-check/SKILL.md) | whether one package is ready for Hackage |
| [release-tests](.agents/skills/release-tests/SKILL.md) | every test that a release must pass |
| [notes](.agents/skills/notes/SKILL.md) | reading and keeping the notes |
| [doc-audit](.agents/skills/doc-audit/SKILL.md) | documentation against the code |
| [review-slice](.agents/skills/review-slice/SKILL.md) | reviewing part of a change |
| [log-triage](.agents/skills/log-triage/SKILL.md) | why a run failed |
| [bench-report](.agents/skills/bench-report/SKILL.md) | comparing two benchmark runs |
| [testbed](repos/testbed/.agents/skills/testbed/SKILL.md) | work on testbed |
| [statsd-rupp](repos/statsd-rupp/.agents/skills/statsd-rupp/SKILL.md) | work on statsd-rupp |

## Documents

- [.agents/notes](.agents/notes/README.md): facts, settled design choices and traps. Read its index first.
- [DEVELOPMENT.md](DEVELOPMENT.md): setting up a computer.
- [README.md](README.md): what the packages are.
