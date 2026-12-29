# Traps

## Git

- `git submodule deinit` and `git clean` destroy unpushed branches and worktrees as `git submodule update` can.
- `git commit-tree` ignores the signing setting: give it `-S`.
- `GHCRTS` set in the environment breaks hpack.

## sediment

- Nothing runs the checks of its C code for you, neither `haskell-dev test` nor the flake. After a change under
  `repos/sediment/cbits`, run `repos/sediment/cbits/check/run.sh`. A new kernel gets its own `*_check.c` there.
- Copy and force whatever leaves a `withMemory` block, or any buffer that is freed or used again, before it goes. A
  lazy read of such memory has given wrong results, with no error.
- haskoin-indexer uses sediment's lower modules but writes its own manifest (`haskoin-indexer-manifest`): what
  sediment adds to its manifest does not reach the indexer's files until the indexer takes it up. Ask before you
  change the indexer's file formats: its upstream works on the same files.

## Nodes and services

- journald drops lines when a service logs very fast: a missing line does not prove that nothing happened.
- Two nodes on one host with Tor's onion service on want the same loopback port: give one its own (`bind=...=onion`),
  or set `listenonion=0`, as the NixOS module does.

## Haskell tools

- A Haskell script outside a package needs `{-# LANGUAGE OverloadedRecordDot #-}`, or ormolu breaks record dots.
- If ormolu rewrites files that your change did not touch, keep what it did and say so.

## Known gaps

- A fleet `Member` of haskoin-store never lets go of its database views when it ends. Only tests make more than one.
- A fleet whose mempool never held a transaction answers `generation` null, so haskoin-wallet refuses a sync there
  that finds a transaction gone. Only a new test network is that empty.
