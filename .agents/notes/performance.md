# Speed and memory

## Aims

- The yardstick is haskoin-indexer: beat it. Read it for ideas, not for its C code.
- Disk space may be spent to gain speed. Memory may not: no bigger caches or nurseries.
- Be sparing with memory in code: no reading of a whole file or table, and no large list or `Map` where a stream, a
  flat byte string or an unboxed vector does. A change that holds data says how much it holds on mainnet.

## Measuring

- Compare times only on a quiet machine. On a busy one, count instructions.
- A consumer NVMe drive slows from heat in a long read, by up to half. Compare processor seconds, or let it cool.
- Flush with `sync -f PATH`, never a bare `sync`, which waits for every drive.
- Work made lazily in one stage is charged to the stage that forces it: force results where they are made.
- In `perf` output of a GHC program, local code shows as a raw address: give it to the nearest symbol before it
  (`nm -n`).

Paths below are in `repos/haskoin-store`.

- `scripts/measure.py` asks `/health` every 2 seconds by default: pass a small `--poll` to time a short start. It has
  no cold cache mode: for a cold run without root, first drop the store's and the node's files from the page cache
  (`posix_fadvise` with `DONTNEED`).
- Do not compare two database folders byte by byte: each draws a random hash seed. Use `scripts/measure.py compare`.
- To compare two versions on real data, see "Comparing two versions" in `docs/measure.md`.
- The benchmarks need a Redis with `maxmemory` set and a `volatile-` policy, for example
  `--maxmemory 1gb --maxmemory-policy volatile-lru`.
- To compare two builds on the web API: a fresh Valkey for each (the benchmark's key is fixed, so one would find the
  other's cache), the same copy of `scripts/bench-web.sh` for both, with `BIN=`, new and old in turn for two rounds.
- Beside haskoin-indexer, which needs no Redis, report Valkey's memory and processor time apart from the store's.
- Check the memory of a first build on the whole chain, or with slowed writes: a doubled heap has hidden from small
  samples and a fast drive.

## Where the time goes

- A first build is limited by the drive with many cores and a fast NVMe, by the processor on a slow 4-core one.
- In block import the largest part is the push on the layer, which sediment merges on one thread.

## Tried, not worth it

Do not try these again without a new reason.

- First build: 2 MiB pages by `madvise` (the join got slower); more tasks than processors (more memory, no faster);
  largest coin ranges first, or ranges of 2^20 transactions; `-A256m` in the address step; other orderings of
  addresses (radix sort, first bits then rank, sorting pairs of key and place); keeping task memory for reuse
  (`mallopt`); zstd levels -1, -5 and -30; btrfs compression off for the temporary files.
- Block import: making the step file's bytes beside the push; reading the next block ahead during catch-up (may pay
  with a slow drive or more cores); placing spent outputs on all cores.
- API queries: larger pages or 256 kB chunks; a bigger hex table; an atomic counter for each item; `-I0.3`; one safe
  C call for each id (use unsafe calls, and only for short work); `-O2 -fspecialise-aggressively
  -fexpose-all-unfoldings`; the `-xn` and `-c` collectors.

## Open leads

- `-C0.001` cut the p99 of light requests beside very large pages in haskoin-indexer. The store does not set it.
- A first build of haskoin-store still takes about three times as long as the indexer on many cores. Profile after
  each change. Not yet tried: telling the drive what the join reads next (`posix_fadvise`), the lock
  `btrfs_inode_lock` in the step of blocks and ids, system time and page faults in the steps of coins and addresses,
  and the map of the block files through the page cache.
- In the scan of a first build, hashing four addresses at once and packing records in C saved 7% of its processor
  time where it was tried.
