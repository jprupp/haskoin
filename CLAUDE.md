# Instructions for Claude

These rules hold for every package under `repos/`. A package has a `CLAUDE.md`
of its own only for facts about its own code; where the two differ, the
package's file wins. haskoin-indexer and haskoin-wallet keep complete files of
their own.

## The project

Haskoin is one project made of several packages, each in its own repository
and a submodule here under `repos/`. The agent that works from this repository
maintains all of them.

- This repository has the only `stack.yaml` and the only flake, which build every
  package from `repos/`. A package has neither, nor any other Nix file; it keeps
  its CI, which builds it with the `stack.yaml` here. haskoin-indexer and
  haskoin-wallet are the exception: they keep their upstream's files.
- Issues and pull requests are open in every package's repository.
- The master branches of haskoin-indexer and haskoin-wallet stay equal to their
  upstream's. Our work on them goes on branches.
- rocksdb-haskell and rocksdb-query are archived: do not use them.

## Changes and releases

- One branch per feature. When it is ready (see below), squash it onto master,
  push, and see CI pass on master. Fix a failure at once.
- A change across packages goes from the leaves up. The CI of a package builds it
  with the newest master of the others. The submodules here are updated last,
  after the merges; they are the only pins between the packages.
- Name the flake here with `?submodules=1`, as in `nix build '.?submodules=1#NAME'`:
  the packages are in the submodules. A new file counts from `git add -N` on.
- Never run `git submodule update`, `git submodule deinit` or `git clean` on a
  checkout that may hold unpushed branches or worktrees.
- Before a release, move to the newest Stackage snapshot, the newest stable
  Bitcoin Core and Bitcoin Cash Node, and the newest stable NixOS branch. Then
  run the full release tests: Stack, the packages and every way to install.
- A release to Hackage, and anything that cannot be undone, needs the
  maintainer's approval.
- Never commit a secret, a private key, an extended public key of a real wallet
  or details of a private server. These repositories are public.
- Tests never run through Cabal directly, only through `haskell-dev` or Stack.

## Build and test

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

- Our own code, not the documented behaviour of a dependency. Undocumented
  behaviour that our code cannot avoid is worth a test that says so.
- Nothing internal to the compiler, the runtime or the system: no live heap,
  collections, resident memory or counts of system calls. Counting what our
  own code asks for is fine.
- A few random cases, and each edge written out as an example. One network,
  unless the code differs by network; one node, unless the nodes differ.
- A program that a test needs comes from the flake, through testbed, never
  from the machine. If it cannot be had the test fails; it does not skip.
- Use a Unix socket where a program offers one. Add no relay where it does not.
- GitHub CI is one job, Stack on Ubuntu with the system's libraries. Heavier
  tests run locally before a release.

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

Every line of code is under 120 columns: Haskell, `package.yaml`, workflows,
scripts and the examples in the documentation. Split a long string with
`unwords [...]`, `unlines [...]` or a string gap (`\` at the end of a line and at the
start of the next), and a long constant into pieces of equal width. Leave a
line long only where a tool needs it so (a URL, a lock file). List them with
`git ls-files '*.hs' '*.yaml' '*.md' | xargs grep -n '.\{120,\}'`.

## Scripts

Multi-line scripts go in their own files, for example under `scripts/`, not
inside a workflow. One that must stay embedded has one command per line, and a
comment for each step that is not obvious.
