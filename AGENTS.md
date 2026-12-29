# Instructions for agents

These rules hold for every package under `repos/`. A package has an `AGENTS.md`
of its own only for facts about its own code; where the two differ, the
package's file wins. haskoin-indexer and haskoin-wallet keep complete files of
their own.

Add no `CLAUDE.md` or `CLAUDE.local.md` here: a tool that finds one may not read this file.

## The project

Haskoin is one project made of several packages, each in its own repository
and a submodule here under `repos/`. The agent that works from this repository
maintains all of them.

- This repository has the only `stack.yaml` and the only flake, which build every
  package from `repos/`. A package has neither, nor any other Nix file.
  haskoin-indexer and haskoin-wallet are the exception: they keep their
  upstream's files. The flake here builds them too, against the packages in
  `repos/`, but the `stack.yaml` does not.
- No repository has CI on GitHub. Every check and test runs on the maintainer's
  computer, in containers and virtual machines where it needs them.
- Issues and pull requests are open in every package's repository.
- The other packages are built as if haskoin-indexer and haskoin-wallet did not
  exist: neither ever holds back a change. The master of each is its upstream's
  with our commits on top. To take the upstream's, reset master to it and apply
  our commits again.
- rocksdb-haskell and rocksdb-query are archived: do not use them.
- [.agents/notes](.agents/notes/README.md) holds reference for agents: facts about the work, what the maintainer
  has settled, and the traps. Read its index first. Read its design file before you propose a change of design,
  or remove or bring back a feature.

## Changes and releases

- All work happens on a feature branch, here and in every submodule it touches.
  Create it before the first commit. Never commit to master while coding: master
  receives only finished, squashed features.
- Keep master free of noise: one commit for each feature in each repository, with
  no fixups or work in progress. On a feature branch, commit as often as you like.
- Every commit and tag is signed, as the maintainer's git is set up to do. Never
  turn signing off or pass `--no-gpg-sign`; only a test's throwaway repository
  may. `git commit-tree` ignores the setting: give it `-S`. If signing fails,
  stop and say so. Nothing unsigned is pushed or released. The upstreams of
  haskoin-indexer and haskoin-wallet do not sign, so there only our commits are.
- The project changes in one step. A feature has one branch name, in this
  repository and in each package that it touches; the submodules that it does not
  touch stay at the head of their master. Outside of this: haskoin-indexer and
  haskoin-wallet.
- Nothing is pushed, branch or master, until everything compiles together, here:
  `stack build --test --no-run-tests --bench --no-run-benchmarks`. A push sends the
  packages first and this repository last, so it never names a commit that
  GitHub lacks: `git push --recurse-submodules=on-demand`.
- Nothing reaches master until every package under `repos/` passes its tests, not
  only those the feature touches, and each package touched is ready (see below).
  Only haskoin-indexer and haskoin-wallet do not hold back the others.
- To merge: squash the branch onto master in every package, point the submodules
  here at the squashed commits, squash here, push as above, and delete the branch,
  local and remote, in every repository that had it. The submodules are the only
  pins between the packages.
- Name the flake here with `?submodules=1`, as in `nix build '.?submodules=1#NAME'`:
  the packages are in the submodules. A new file counts from `git add -N` on.
- Never run `git submodule update`, `git submodule deinit` or `git clean` on a
  checkout that may hold unpushed branches or worktrees.
- Before a release, move to the newest Stackage snapshot, the newest stable
  Bitcoin Core and Bitcoin Cash Node, and the newest stable NixOS branch. Then
  run all the release tests: Stack, the packages and every way to install (see
  "What to test"). No release goes out until every one of them passes.
- A release to Hackage, and anything that cannot be undone, needs the
  maintainer's approval.
- Never commit a secret, a private key, an extended public key of a real wallet
  or details of a private server. These repositories are public.
- Tests never run through Cabal directly, only through `haskell-dev` or Stack.

## Build and test

- A new computer: [DEVELOPMENT.md](DEVELOPMENT.md) says what to install and how to prove that it works, and
  `scripts/check-dev-machine` says what a computer lacks.
- Build: `haskell-dev build`. All tests: `haskell-dev test`. One spec:
  `haskell-dev test Psbt` (a word of the module name;
  `--match "/Haskoin.Block/merkle trees/"` narrows it). Documentation:
  `haskell-dev docs`.
- `haskell-dev` is a script of [jprupp/tools](https://github.com/jprupp/tools)
  and must be on the `PATH`. A package's settings for it are in its
  `haskell-dev.toml`. A change to the script is a change to jprupp/tools.
- It runs Cabal in the package's development shell of the flake here, in
  `dist-haskell-dev-nix*` of the package. A new module must be in git (`git add -N`) first.
- A change is ready when one pass of `haskell-dev test` and `haskell-dev docs`
  succeeds. `stack build`, `stack test`, `stack haddock` and `stack bench`, with the
  name of the package, are the release build: do not mix them with `haskell-dev` in one session, since each
  switch compiles everything again.
- `haskell-dev` builds without optimisation: never time anything with it.
- A Stack that comes from Nix, as in `nix shell nixpkgs#stack`, always runs with
  `STACK_ROOT=~/.cache/stack-nix`, never against `~/.stack`: sharing it breaks
  the installed Stack.
- Before the first use of any `STACK_ROOT` other than `~/.stack`, link the hooks
  into it: `mkdir -p "$STACK_ROOT" && ln -sfn ~/.stack/hooks "$STACK_ROOT/hooks"`.
  Without the hook there, Stack downloads a GHC of its own, several gigabytes for
  each version, instead of using GHCup's.
- Format with `haskell-format` (ormolu). Run hpack first when a module is new.

## Code

- Simplicity first. A small gain does not justify new machinery; a very large
  one may, if the complexity stays in one place, tested and explained.
- Plain types and plain `IO`: no monad transformers (Conduit is the
  exception), no `MonadIO` or `MonadUnliftIO` in a new API, no Liquid Haskell.
- No silent default in place of a partial function: `fromMaybe 0` hides a
  broken invariant even where a guard makes it unreachable today. Prefer a
  type that cannot hold the bad value, then `Maybe` or `Either`, then a loud
  `error` that names the function and the invariant.
- Haskell first. Where measured gains justify native code, prefer Rust to C.
- No limit or cost tuned to one machine: measure what the work uses, and adapt.
- Concurrent code is right by design: state what must hold, model it as a pure
  machine, check the model. Do not stack fixes on a design that fails.
- Edit `package.yaml`, never the `.cabal` file: hpack writes it, and git keeps
  the result.
- Version bounds admit the versions of the pinned nixpkgs as well as the
  Stackage snapshot's. No jailbreak, no `allow-newer`. The Nix shell ignores
  bounds: compare them by hand when a pin moves.
- `haskell-dev test` builds no benchmark: build them when a signature they
  use changes.

## Tests rest on events, not on time

A test passes or fails only on an event: a message seen, a thread's state, a
variable the code fills, a count. No sleep-then-look, no "nothing happens
within N ms", no elapsed-time bound, no timeout whose expiry is the pass. A
timeout is a generous backstop whose expiry is a failure. Polling in place of
an event backs off from tens of milliseconds to a few hundred. Where
`threadDelay` is the honest tool (pacing, simulated work), a one-line comment
says why.

## What to test

- Regtest and testnet only, with extended public keys that are not sensitive.
  Speed measurements may also run on mainnet, with such keys. No test or
  measurement uses the key or the requests of a real wallet or user.
- Our own code, not the documented behaviour of a dependency. Undocumented
  behaviour that our code cannot avoid is worth a test that says so.
- Nothing internal to the compiler, the runtime or the system: no live heap,
  collections, resident memory or counts of system calls. Counting what our
  own code asks for is fine.
- A few random cases, and each edge written out as an example. One network,
  unless the code differs by network; one node, unless the nodes differ.
- A program that a test needs comes from testbed, which takes it from the flake.
  Where the version matters it has a variable of its own (`inVariable`), so that
  testbed never takes the machine's.
- A test whose program cannot be had is pending, for a user. A check of ours
  sets `TESTBED_NO_SKIP=1`, as `haskell-dev` and the flake do: there it fails.
- Use a Unix socket where a program offers one. Add no relay where it does not.
- Before a release, every package runs `haskell-dev test` and `haskell-dev docs` by
  itself, and haskoin-store its long tests: the packages, the pod and every
  installation (its `docs/testing.md`).

## Documentation goes with every change

A change is not finished until the documentation it affects is updated, in the
same commit. If it needs none, say so and why.

- `README.md`: the examples must still compile, and version numbers must name
  the current release.
- `CHANGELOG.md`: under the next version, in the format of
  [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).
- Haddock: every new declaration, and any comment the change made wrong.

Write for a human reader, in plain words and short sentences. Start with what a
thing is for, then how to use it: what problem it solves, why it is designed
so, when not to use it. Describe the current design, with no history. Say each
thing once and link to it, and keep to the structure the README has.

`haskell-dev docs` must report nothing: no broken markup, no comment problem.

## Line length

Every line of code is under 120 columns: Haskell, `package.yaml`, scripts and
the examples in the documentation. Split a long string with `unwords [...]`,
`unlines [...]` or a string gap (`\` at the end of a line and at the start of
the next), and a long constant into pieces of equal width. Leave a line long
only where a tool needs it so (a URL, a lock file). `haskell-dev` refuses a
longer line that a change adds. List them all with
`git ls-files '*.hs' '*.yaml' '*.md' | xargs grep -n '.\{120,\}'`.

## Scripts

Multi-line scripts go in their own files, for example under `scripts/`, not
inside another file. One that must stay embedded has one command per line, and a
comment for each step that is not obvious.

## Skills

A skill is the method for one job, in the open [Agent Skills](https://agentskills.io) format: `SKILL.md` in a folder
of `.agents/skills/`. An agent that does not find them there by itself reads the one whose description fits the job.

- Write a skill for any agent and any computer: no name of a model, a vendor's tool, a private server or a path
  of one machine. It may use this repository, its packages and public programs.
- What a program can do goes into a script under `scripts/`, which a person can run without an agent.
- A skill that only reads suits a subagent, where there are any. Its report then stays short.
- A skill says what its report holds, never where it goes. That is for whoever asks: a page, a file, an issue, or
  another skill that publishes. Without a word on it, the report is the reply. Nothing is made public unasked.
