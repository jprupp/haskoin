# Releases and packaging

The steps are in the `release` skill, the checks in the `release-check` and `release-tests` skills.

## Releasing

- Use `scripts/cells_release.py` for batch releases: it builds every package's Hackage `sdist` + Haddock docs
  archives (and `haskoin-store`'s `.deb`/`.rpm` packages + fast packaging checks) in parallel on Cells VMs, then runs
  `repos/tools/haskell-release --sdist=... --docs=...` locally on the signing host so GPG keys, `hackage.toml`, and
  server credentials never leave the host.
- Never print the Hackage account file of `haskell-release`.
- A version bound that breaks Stackage can be put right by a revision of the `.cabal` file on Hackage, without a
  release. A revision needs the maintainer's approval as a release does.
- `scripts/stackage_check.py` looks at the packages named on its command line, or, with none, at those in its
  `PACKAGES` list: add a package to the list when it first goes to Hackage.
- While release tests run in a checkout, start no other `stack build` there: Stack can replace a library that the run
  uses.
- A new package on ghcr starts private, and only the maintainer can make it public: give the maintainer the link.

## Upstream's own builds

haskoin-indexer and haskoin-wallet each have their own `stack.yaml`, which pins unreleased libraries by commit.
A build of the indexer from Hackage alone stays broken until warpy-server 0.2, haskoin-core 5, haskoin-client 1 and
sediment 0.1 are on Hackage.

## Bitcoin Cash: blocks every minute from 2027-05-15 12:00 UTC

The upgrade is CHIP-2025-03. Chipnet has had it since 2026-11-15.

- The pinned Bitcoin Cash Node (`nix/nodes/bitcoin-cash-node.nix`, 29.2.0) does not know the new rules. It takes the
  upgrade time as its own expiry: after it, its RPC refuses calls. Before May 2027, whatever runs a node must pin one
  that has the rules, tried on chipnet.
- haskoin-core has the ticks and the subsidy (`claude-notes/ticks.md`), haskoin-store the limits of a stuck node
  (`docs/block-gaps.md`). No test of the store runs a real node across the switch.
- In haskoin-store, `closeBlocks = 2` and `laggingBlocks = 3` count blocks, not time. `closeBlocks = 2` is the
  maintainer's choice. The maintainer has not confirmed the limits of a stuck node: do not take them as settled.
- haskoin-wallet counts coinbase maturity, lock times and the blocks of fee rates as blocks of ten minutes. Do not
  add the new block time to it until the maintainer asks: it is to be written anew, not ported.
