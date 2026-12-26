# Haskoin

Haskoin is a set of Haskell packages for Bitcoin and Bitcoin Cash: a library, a
block chain store with a web API, an indexer and a wallet, and the smaller
libraries they are built on.

Each package has its own repository. This one ties them together: it records a
commit of each as a Git submodule, and it has the instructions for Claude that
they share ([CLAUDE.md](CLAUDE.md)).

## Packages

| Package | What it is |
|---|---|
| [haskoin-core](https://github.com/jprupp/haskoin-core) | Bitcoin and Bitcoin Cash library: keys, addresses, scripts, transactions, signing |
| [haskoin-store](https://github.com/jprupp/haskoin-store) | Stores the block chain and serves it over a REST API |
| [haskoin-client](https://github.com/jprupp/haskoin-client) | Client, endpoints and data types of that API |
| [haskoin-indexer](https://github.com/jprupp/haskoin-indexer) | Block chain indexer for haskoin-wallet |
| [haskoin-wallet](https://github.com/jprupp/haskoin-wallet) | Command-line wallet (BIP-44) |

Libraries they use:

| Package | What it is |
|---|---|
| [secp256k1-haskell](https://github.com/jprupp/secp256k1-haskell) | Bindings for libsecp256k1 |
| [warpy](https://github.com/jprupp/warpy) | JSON web APIs described as plain Haskell values |
| [warpy-server](https://github.com/jprupp/warpy-server) | The server of warpy |
| [sediment](https://github.com/jprupp/sediment) | A store for data that only grows |
| [bytewise](https://github.com/jprupp/bytewise) | A small, fast binary serializer |
| [nqe](https://github.com/jprupp/nqe) | Concurrency library inspired by Erlang/OTP |
| [murmur3](https://github.com/jprupp/murmur3) | The MurmurHash3 x86_32 algorithm |
| [statsd-rupp](https://github.com/jprupp/statsd-rupp) | StatsD client |
| [testbed](https://github.com/jprupp/testbed) | Podman containers for tests |
| [tools](https://github.com/jprupp/tools) | Scripts shared by the packages: release, format, test |

To use a package, follow the README of its own repository. You don't need this
one.

## Get everything

```sh
git clone --recurse-submodules https://github.com/jprupp/haskoin.git
```

The packages are in `repos/`.

## Report a bug, ask for a feature or send a change

Use the repository of the package. If you don't know which one it is, or it is
about several, [open an issue here](https://github.com/jprupp/haskoin/issues).
See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT for this repository. Each package has its own license file.
