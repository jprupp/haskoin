---
name: run-tests
description: Write, run or debug the tests of a Haskoin package. Use before writing, changing or running any test, benchmark or trial run with a node or with keys, and when a test fails now and then, hangs or cannot find a program.
---
# Tests

## Rules

- Tests rest on events, never on time.
- Test with no sensitive keys.

## Run

- All of a package: `haskell-dev test`, in the package. One spec: `haskell-dev test Psbt` (a word of the module name;
  `--match "/Haskoin.Block/merkle trees/"` narrows it).
- Every package at once: `scripts/run_checks.py run merge` here.
- Tests run on regtest and testnet, with generated keys or published vectors.

## The rest

Read [testing.md](../../notes/testing.md): reading a run's result, writing a test that waits on events, programs from
testbed, networks, concurrency and hangs, and the tests that are known to fail now and then. The package's own notes
say the rest. A long log: the [log-triage](../log-triage/SKILL.md) skill.
