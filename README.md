# Haskoin

Haskoin is a set of Haskell packages for Bitcoin and Bitcoin Cash: a library, a
block chain store with a web API, an indexer and a wallet, and the smaller
libraries they are built on.

Each package has its own repository. This one ties them together: it records a
commit of each as a Git submodule, and it has what builds them, the one
`stack.yaml` and the one Nix flake of the project. The packages have neither, so
that every package is built with the same compiler and the same dependencies, and
with each other's code as it is here. The instructions for agents that they share
are here too ([AGENTS.md](AGENTS.md)).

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

To use a library in your own project, take it from
[Hackage](https://hackage.haskell.org/user/jprupp): you don't need this
repository. To build a package from its source, build it from here.

## Get everything

```sh
git clone --recurse-submodules https://github.com/jprupp/haskoin.git
cd haskoin
```

The packages are in `repos/`. After a `git pull`, `git submodule update --init`
takes the commits that go with it.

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

In the folder of a package Stack finds this `stack.yaml` by itself. `stack build`
without a name builds every package, also there, so name the one you want.

haskoin-indexer and haskoin-wallet are not in this `stack.yaml`: they follow
other repositories, and each has a `stack.yaml` of its own.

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
nix flake show '.?submodules=1'              # all that there is
```

This builds what is in the folders of `repos/`, edits included. A new file counts
from `git add` on. `haskell-dev`, of [tools](https://github.com/jprupp/tools), does
the same from the folder of a package.

`nix flake check '.?submodules=1'` runs the tests of every package but
haskoin-indexer and haskoin-wallet. To test one of these two, build it.

## Change a package

[DEVELOPMENT.md](DEVELOPMENT.md) says how to set up a computer for this.

Work in its folder in `repos/`, on a branch of its own repository. A change of
several packages is merged there from the leaves up, and this repository moves its
submodules last. A new dependency goes in the package's `package.yaml`, and here in
`stack.yaml` if the snapshot lacks it and in `nix/` if nixpkgs does.

Versions that are written both in `nix/` and in a package must agree:
`scripts/check-nix-pins` compares them. `scripts/publish-nix-cache` writes the binary
cache of a commit, and says whether a commit installs from the published one without
compiling. haskoin-store's
[docs/nix.md](https://github.com/jprupp/haskoin-store/blob/master/docs/nix.md) says more.

`scripts/run_checks.py` runs the checks that a merge or a release needs, side by side,
and reports them as text, Markdown, HTML or JSON. `scripts/merge_feature.py` puts a
branch that passed them on master, in every repository that it touches. Each explains
itself with `--help`.

[.agents/skills](.agents/skills) has instructions for these and other jobs, such as a
review or a check of the documentation, in the open format that most coding agents
read. They work with any agent, and a person can follow them too.

## Report a bug, ask for a feature or send a change

Use the repository of the package. If you don't know which one it is, or it is
about several, [open an issue here](https://github.com/jprupp/haskoin/issues).
See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT for this repository. Each package has its own license file.
