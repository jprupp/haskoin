# What is settled

Choices of the maintainer that neither [AGENTS.md](../../AGENTS.md) nor a package's documents say. Each stands until
the maintainer changes it. If you think one is wrong, say so, with figures: do not undo it.

## Simplicity

Aim for 80% of a requirement with 20% of the code. A complex change comes with a text on its architecture, and
figures.

## Keep, and do not bring back

Do not propose to remove any of these from haskoin-store:

- the adaptive admission control, with CoDel;
- the update of cached extended public keys at each block: wallet traffic relies on it;
- the reading of blocks from the node's files;
- the bootstrap that runs beside the block import;
- the Grafana dashboard, which users need;
- the pair of numbers that orders the states of a fleet.

Do not propose to bring back request tokens or a price for each request, command-line options that became constants,
a mode of the store without Redis, or peer-to-peer code and validation in the store: the node does both.

Code that haskoin-wallet or haskoin-indexer uses, on any of their branches, is not dead.

## haskoin-store

- The keeper has few rules. Do not add one only to avoid an election, although a new keeper builds the mempool again.
- Do not add a reading of the node's whole mempool at each block or on a clock. On Bitcoin Cash, the sweep after
  each block stays.
- No answer holds a transaction both as unconfirmed and as confirmed. A transaction that is lost answers a plain 404.
- A short stall is better than an answer known to be out of date.
- The speed of a reorganisation does not matter.
- The time to take in a new block is good enough: do no more work on it unasked.
- Monitoring reads `/health`: say so when a change alters it.
- Store 2 (tag `v2.3.0`) is still maintained: its database format is final, its Redis layout may change. A change lands
  on the current store first.

## warpy

Authentication with passkeys is meant to come. The rest of the design is in `repos/warpy/DESIGN.md`.

## Packages and packaging

- testbed is for every Haskell developer: nothing in it is particular to Haskoin, and a user of Stack or Cabal needs
  no Nix.
- jprupp/tools holds the shared scripts, and no Nix.
- haskoin-store runs as one Podman pod for each network, set up with Quadlet the way Podman's documents do it: images
  only, never `Rootfs=`, and no containers for extras such as I2P or CJDNS. The aim is strict immutability and the
  standard container form.
- Package a program only in ways that the programs under it (the node, Valkey, Podman) support.

## Haskell and native code

- Plain `IO` is the choice for the future, not a stop-gap. Do not rewrite existing code for it unasked.
- An effects library (bluefin was considered) is put off, because of its risks. Until then: pure step functions, and
  records of `IO` functions at the boundary.
- The C code that exists stays. Do not propose to rewrite it, or to share it between haskoin-store and
  haskoin-indexer.

## Pure tests: agreed, paused

Tests that need a live node and Valkey are to give way to tests of pure state machines. Do not start this unasked.
The design so far:

- one step function that production and tests share, with a thin `IO` shell;
- a small simulator of each external program, only for the RPC calls and ZeroMQ topics we use;
- scenarios written once as data, run on the simulator, and on the real program before a release;
- no effects library.

The peer-to-peer state machines that haskoin-core removed in commit d9b28c4f show the pattern.
