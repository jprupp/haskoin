---
name: feature
description: Make a change to Haskoin, from the branch to a committed, tested and documented result. Use before any change or commit of code, configuration or documentation, here or in a package, however small, and before designing one.
---
# Make a change

Read [the notes](../../notes/README.md) that fit the task first.

## Rules

- Do all work on a feature branch.
- Sign every commit. If signing fails, stop and say so.
- Build with `haskell-dev`.
- Format with `haskell-format` before committing.
- Edit `package.yaml`, never the `.cabal` file.
- Change documentation in the same commit as the code.
- Follow the Bitcoin specs.
- Never turn away a transaction the node accepted.

Tests have rules of their own, in the [run-tests](../run-tests/SKILL.md) skill.

## 1. Branch

A feature has one branch name, here and in every package that it touches. Create it before the first commit. The
submodules that it does not touch stay at the head of their master. haskoin-indexer and haskoin-wallet are branched
and merged apart. On a feature branch, commit as often as you like.

## 2. Build

- `haskell-dev build`, in the package. Documentation: `haskell-dev docs`.
- `haskell-dev` is a script of [jprupp/tools](https://github.com/jprupp/tools) and must be on the `PATH`; a change to
  it is a change to jprupp/tools. A package's settings for it are in its `haskell-dev.toml`.
- It runs Cabal in the package's development shell of the flake here, in `dist-haskell-dev-nix*` of the package. A new
  module must be in git (`git add -N`) first. Tests do not run through Cabal directly.
- A new module: run hpack first. It writes the `.cabal` file from `package.yaml`, and git keeps the result.
- It builds without optimisation: time nothing with it.
- `stack build`, `stack test`, `stack haddock` and `stack bench` are the release build. In one session with
  `haskell-dev`, each switch compiles everything again.
- A Stack that comes from Nix (`nix shell nixpkgs#stack`) needs `STACK_ROOT=~/.cache/stack-nix`: sharing `~/.stack`
  breaks the installed Stack. Before the first use of any other `STACK_ROOT`, link the hooks into it, or Stack
  downloads a GHC of its own: `mkdir -p "$STACK_ROOT" && ln -sfn ~/.stack/hooks "$STACK_ROOT/hooks"`.
- Name the flake here with `?submodules=1`, as in `nix build '.?submodules=1#NAME'`. A new file counts from
  `git add -N` on.
- Version bounds admit the versions of the pinned nixpkgs and of the Stackage snapshot. The Nix shell ignores bounds:
  compare them by hand when a pin moves.

## 3. Format and test

- `haskell-format`, in the package.
- `haskell-dev test`, and `haskell-dev test WORD` for one spec; see the [run-tests](../run-tests/SKILL.md) skill.
- `haskell-dev test` builds no benchmark: build them when a signature that they use changes.

## 4. Document

If a change needs no documentation, say so and why.

- `README.md`: the examples still compile, and version numbers name the current release.
- `CHANGELOG.md`: under the next version, as [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).
- Haddock: every new declaration, and any comment the change made wrong.
- Say what a thing is for, then how to use it and when not to. `haskell-dev docs` reports nothing when all is well.

## 5. Finish

The branch is ready when one pass of `haskell-dev test` and `haskell-dev docs` succeeds, and everything compiles
together here: `stack build --test --no-run-tests --bench --no-run-benchmarks`. Then the
[merge-feature](../merge-feature/SKILL.md) skill.
