# Testing

## Reading a run

- The total line of `haskell-dev test` does not count a test process that crashed: it can say "0 failures" while the
  run fails. Read the exit code, and what is printed above the total.
- Use `set -o pipefail` in a command that gates: `| tail` hides a failure.
- `haskell-dev` starts the test program in your own environment, not the flake's shell, and sets
  `TESTBED_NO_SKIP=1`. Without Podman, testbed's container tests then fail: run them with `TESTBED_NO_SKIP=` to have
  them pending.
- haskoin-indexer's specs that need a node are pending, not failed, when none can be had, unless `CI=true`. Those
  that run the built `haskoin-indexer` are pending when it is not beside the test program. Read the pending count.

## Concurrency and hangs

- Reproduce a failure before you fix it.
- When code that shares state shows a bug, say what must hold from end to end, model it, check the model, then fix.
- Pieces that pass alone prove nothing of the whole. Check that things arrive, not only that nothing wrong happens.
- A race can hide from one run: run the spec of a concurrency change about 50 times before you hand it over.
- A run that looks hung: look at its processor time and at `/proc/PID/task/*/wchan` first. Some specs of
  haskoin-indexer only wait for the disk: run them with `TMPDIR=/dev/shm`.

## A test that fails now and then

haskoin-store's integration test "tells each client of the transactions it chose, and takes up where it left" has
timed out on a loaded computer, waiting for a client to hear of the events (seed 403656067). It passed when run
alone. The cause is not known: a lost event, or a backstop too short.

## Writing tests that wait on events

- To show that something does not happen, wait for a later event that can only come after it: a second block, a
  marker in the output, a query that a process answers in order (as in `repos/nqe/test/Spec.hs`).
- To know that a thread has gone as far as it can, wait until it is blocked: `blockedWithin`, `blockedOnStm` (in the
  `Backoff.hs` modules of haskoin-store's integration tests and of haskoin-indexer's tests).
- To test that a cost does not grow, bound the bytes allocated at two sizes, not the time (`growsAtMost` in
  `repos/haskoin-core/test/Haskoin/Cost.hs`).
- A time limit turned into a generous backstop no longer guards the cost: add a count.
- To test a delay or a rate, make the pause an argument of the code, as `onChangeWith` of haskoin-store does.
- Keep a test's sleeps in a module whose name ends in `Backoff.hs`: where `haskell-dev.toml` sets `test-timing`,
  `haskell-dev` warns of a sleep or a clock read elsewhere. A justified one is fine.
- After you rewrite a test, break the code on purpose and see it fail. Give it a backstop: some breakage hangs it.

## testbed

- It makes each workspace under `TMPDIR`: a long path leaves no room for a Unix socket.
- It tries to get each program once in a test process and keeps a failure, so many tests that "cannot be had" are
  one failed attempt.
- A missing program makes a test pending by an Hspec exception. In a thread joined with async's `link` that is a
  failure instead.

## Networks and programs

- Tests run on regtest and testnet. Speed measurements may also run on mainnet, with keys that are not sensitive.
- A network or a node is one where the code does not differ between them.
- A program that a test needs comes from testbed, which takes it from the flake. Where the version matters it has a
  variable of its own (`inVariable`), so that testbed never takes the machine's.
- A test whose program cannot be had is pending, for a user. A check of ours sets `TESTBED_NO_SKIP=1`, as
  `haskell-dev` and the flake do: there it fails.
- Programs are reached through Unix sockets where they offer one.
- What our code assumes about a node or about Redis has a test against the real program.
- Undocumented behaviour of a dependency that our code cannot avoid gets a test that says so.

## Waiting

- A timeout is a generous backstop whose expiry is a failure. Polling in place of an event backs off from tens of
  milliseconds to a few hundred.
- Where `threadDelay` is the honest tool (pacing, simulated work), a one-line comment says why.
