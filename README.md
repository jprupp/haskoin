# Haskoin

Haskoin is a set of Haskell packages for Bitcoin and Bitcoin Cash: a library, a
block chain store with a web API, an indexer and a wallet, and the smaller
libraries they are built on.

Each package has its own repository under `repos/`. This workspace pins their
commits as Git submodules. The Nix flake builds all the Haskell packages together.
The shared [Stack plan](stack.yaml) covers all except haskoin-indexer and
haskoin-wallet, which keep their own plans. The indexer also has its own flake.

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
| [testbed](https://github.com/jprupp/testbed) | Other programs for tests, from the PATH, Nix or Podman |
| [tools](https://github.com/jprupp/tools) | Scripts shared by the packages: release, format, test |

Released libraries are available on [Hackage](https://hackage.haskell.org/user/jprupp).
Use this workspace to build from source or try unreleased changes.

## Get everything

```sh
git clone --recurse-submodules https://github.com/jprupp/haskoin.git
cd haskoin
```

After pulling changes, check each affected submodule for local edits and
unpushed commits. Only in a clean checkout with no unpushed work, run
`git submodule update --init` to match the recorded commits.

## Build with Stack

```sh
stack build haskoin-store       # one package, with what it needs
stack test haskoin-core         # its tests
stack install haskoin-store     # copy its programs to ~/.local/bin
```

The C libraries that the packages need are `libsecp256k1` and `zlib`, with
`pkg-config`: `libsecp256k1-dev`, `zlib1g-dev` and `pkg-config` on Debian and
Ubuntu. `stack --nix` takes them and the test programs from this flake instead
(`nix/stack-shell.nix`).

Stack searches parent directories for `stack.yaml`. Name the package even
when working inside it, since an unnamed build uses the whole plan. For
haskoin-indexer and haskoin-wallet, run Stack in the package directory.

## Install with Nix

One flake has every program. Each command installs one of them, and needs no clone:

```sh
nix profile install 'git+https://github.com/jprupp/haskoin?submodules=1#haskoin-store'
nix profile install 'git+https://github.com/jprupp/haskoin?submodules=1#haskoin-indexer'
nix profile install 'git+https://github.com/jprupp/haskoin?submodules=1#haskoin-wallet'    # the program is hw
```

A `github:` reference does not work, as GitHub leaves the submodules out of its
archives.

## Build with Nix

The flake has the packages, their checks and a development shell for each, named
after the package. Always ask for the submodules with `?submodules=1`, as the
packages are in them:

```sh
nix build '.?submodules=1#haskoin-store'     # the programs of the store, with its tests
nix develop '.?submodules=1#haskoin-core'    # GHC with what haskoin-core and its tests need
nix build '.?submodules=1#checks.x86_64-linux.haskoin-core'  # run the library tests
nix flake show '.?submodules=1'              # all that there is
```

Nix sees edits to tracked files. Use `git add -N` in the package for a new file.
See [development with Nix](DEVELOPMENT.md#nix-builds-and-pins) for the cache and dependency pins.

`nix flake check '.?submodules=1'` runs the tests of every package but
haskoin-indexer and haskoin-wallet. To test one of these two, build it.

## Change a package

See [the development guide](DEVELOPMENT.md) for setup and the
[daily workflow](DEVELOPMENT.md#daily-workflow) for building and testing a change.
[CONTRIBUTING.md](CONTRIBUTING.md) explains where to send issues and pull requests.
[AGENTS.md](AGENTS.md) lists the project rules and workflows.

## License

MIT for this repository. Each package has its own license file.
