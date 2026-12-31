# Developing Haskoin

Already set up? Go to the [daily workflow](#daily-workflow).

What a new computer needs to build, test, release-test and push Haskoin. Follow the steps in order, run
`scripts/check-dev-machine` to see what is still missing, and end with the commands that
[prove it works](#7-prove-it). The rules of the work are in [AGENTS.md](AGENTS.md) and the skills it lists.

## The computer

- **System:** Linux on x86_64. Fedora 45 is what the project is developed and tested on. Ubuntu 26.04 works too,
  with [a few steps more](#ubuntu). Nix builds for aarch64 are untested.
- **Memory:** 16 GB at least, 32 GB to be comfortable. The checks before a merge or a release plan up to 14 GB
  each, and run side by side in what is free.
- **Processors:** 8 or more. With fewer it works, slowly: the largest virtual machines of the release tests ask for 8.
- **Disk:** 150 GB free. After the release tests, everything together takes about 100 GB: Nix's store 40, GHC and
  Stack 22, images and caches of virtual machines 20, Podman 13, the checkout with its builds 10.
- **KVM,** for the release tests: `/dev/kvm`. A virtual machine needs nested virtualisation to have it.

## 1. System packages

On Fedora 45:

```sh
sudo dnf install git gnupg2 openssh-clients curl python3 rsync util-linux gcc gcc-c++ make xz perl \
    gmp-devel ncurses-compat-libs pkgconf-pkg-config zlib-ng-compat-devel libsecp256k1-devel libasan libubsan \
    nix nix-daemon podman skopeo qemu-system-x86-core qemu-img genisoimage gh glibc-all-langpacks
sudo systemctl enable --now nix-daemon
```

`glibc-all-langpacks` is for the programs that Nix builds, the tests among them. Without it they know only ASCII,
and tests that read or print other characters fail.

On Ubuntu 26.04:

```sh
sudo apt-get update
sudo apt-get install git gnupg openssh-client curl python3 rsync util-linux build-essential xz-utils perl \
    libffi-dev libgmp-dev libncurses-dev pkg-config zlib1g-dev libsecp256k1-dev \
    nix-bin nix-setup-systemd podman uidmap skopeo qemu-system-x86 qemu-utils genisoimage gh
```

### Ubuntu

Ubuntu's Nix needs flakes switched on, you in its group and its programs on your `PATH`. KVM needs a group too.

```sh
echo 'experimental-features = nix-command flakes' | sudo tee -a /etc/nix/nix.conf
sudo systemctl restart nix-daemon
sudo usermod -aG nix-users "$USER"
sudo usermod -aG kvm "$USER"
printf '\n%s\n' 'export PATH="$HOME/.nix-profile/bin:$PATH"' >> ~/.bashrc
```

Log out and in again, so that the groups count.

Ubuntu also restricts unprivileged user namespaces. The checks of the C code of haskoin-indexer
(`repos/haskoin-indexer/cbits/check/run.sh`) need them. This allows them, to every program on the computer:

```sh
echo 'kernel.apparmor_restrict_unprivileged_userns = 0' | sudo tee /etc/sysctl.d/60-userns.conf
sudo sysctl --system
```

It switches off a protection of Ubuntu. Leave it on if you will not work on that C code.

## 2. Haskell

Stack builds what is released. [GHCup](https://www.haskell.org/ghcup/) installs it:

```sh
curl --proto '=https' --tlsv1.2 -sSf https://get-ghcup.haskell.org |
    BOOTSTRAP_HASKELL_NONINTERACTIVE=1 BOOTSTRAP_HASKELL_ADJUST_BASHRC=1 sh
```

That also installs the hook `~/.stack/hooks/ghc-install.sh`, with which Stack takes its compilers from GHCup
rather than downloading its own. Open a new shell afterwards.

## 3. The code

[Clone the workspace with its submodules](README.md#get-everything).
From its root, add the upstream remotes if you work on the indexer or wallet.

```sh
git -C repos/haskoin-indexer remote add tz https://github.com/tzwierzbicki/haskoin-indexer.git
git -C repos/haskoin-wallet remote add tz https://github.com/tzwierzbicki/haskoin-wallet.git
```

## 4. The project's tools

In the root of the checkout:

```sh
# The line break first matters: GHCup leaves ~/.bashrc without one at its end.
printf '\n%s\n' "export PATH=\"$PWD/repos/tools:\$PATH\"" >> ~/.bashrc
export PATH="$PWD/repos/tools:$PATH"
nix profile add --inputs-from . nixpkgs#ormolu nixpkgs#hpack
nix profile add --inputs-from . nixpkgs#wrk       # only to run benchmarks
```

`haskell-dev` and `haskell-format` are [jprupp/tools](repos/tools/README.md), which is in `repos/tools`.
`ormolu` and `hpack` come from the nixpkgs that the flake pins: another version formats code, or writes `.cabal`
files, differently. `wrk` is not needed for everyday work: it loads the web API in benchmarks.

A program started without a terminal, such as a service that runs agents, does not read `~/.bashrc`: give it the
same `PATH`, and a `LANG` that is UTF-8.

### Binary cache

The flake advertises the project's signed x86-64 Linux cache. A trusted Nix user can accept
the settings with `--accept-flake-config`. For a multi-user installation, configure the daemon
once using the URL and public key from [nix/binary-cache](nix/binary-cache).

```sh
awk '$1 == "url" {print "extra-substituters = " $2}
     $1 == "key" {print "extra-trusted-public-keys = " $2}' nix/binary-cache |
  sudo tee -a /etc/nix/nix.conf
sudo systemctl restart nix-daemon
```

## 5. Signing and GitHub

Only the maintainer can give these two. Without them everything builds and tests, and nothing can be pushed.

- **GitHub access.** Make an SSH key on the new computer (`ssh-keygen -t ed25519`). The maintainer adds its
  public part to a GitHub account that may push to the repositories of jprupp.
- **A GPG key to sign with.** Every commit and tag is signed, and GitHub refuses unsigned ones (not in
  haskoin-indexer and haskoin-wallet, whose upstream does not sign). Make a key on the new computer
  (`gpg --full-generate-key`) with an address that the GitHub account has verified. The maintainer adds its public
  part to the account. No secret needs to be copied from another computer.

Then tell Git:

```sh
git config --global user.name 'Your Name'
git config --global user.email you@example.com
gpg --list-secret-keys --keyid-format long     # the identifier of the key is after the slash
git config --global user.signingkey KEY_ID
git config --global commit.gpgsign true
git config --global tag.gpgsign true
git config --global url.git@github.com:jprupp/.pushInsteadOf https://github.com/jprupp/
ssh -T git@github.com                          # the first time, compare the fingerprint with GitHub's
```

GPG asks for the passphrase of the key in a window or a terminal. An agent or a job that has neither cannot
answer: sign something by hand first, and set `default-cache-ttl` and `max-cache-ttl` in
`~/.gnupg/gpg-agent.conf` if the passphrase is forgotten too soon.

Where needed:

- `gh auth login`, for issues and pull requests.
- A token of Hackage, for a release: see `haskell-release` in [jprupp/tools](repos/tools/README.md).
- `loginctl enable-linger`, on a computer where Podman or long jobs must go on with nobody logged in.

## 6. Check

```sh
scripts/check-dev-machine
```

It changes nothing. It lists what is there and what is missing, and fails while anything is.

## 7. Prove it

In the root of the checkout. The first time, these download compilers and programs.

```sh
(cd repos/murmur3 && haskell-dev test)               # the daily loop, with Nix
stack test murmur3                                   # Stack, which builds releases
(cd repos/testbed && haskell-dev test)               # tests that run programs from Nix and Podman
(cd repos/testbed && haskell-format --mode check)    # the formatter
repos/haskoin-core/cbits/check/run.sh                # the C checks, with the compiler's sanitizers
```

And if the computer is to push:

```sh
echo proof | gpg --local-user "$(git config user.signingkey)" --clearsign    # signs
git push --dry-run origin HEAD:refs/heads/access-check                       # reaches GitHub, pushes nothing
```

To check the whole project before a merge, run

```sh
scripts/run_checks.py run merge
```

A release has more: the skill [release-tests](.agents/skills/release-tests/SKILL.md). Its benchmarks also need a
running Valkey, as [haskoin-store's testing notes](repos/haskoin-store/docs/testing.md#the-benchmarks) say.

## Daily workflow

After [setting up the tools](#4-the-projects-tools), work in the package directory.
For example, from the workspace root run `cd repos/haskoin-core`.

```sh
haskell-dev build                    # compile without optimisation
haskell-dev test                     # build and run the suite
haskell-dev test Psbt                # select modules by name
haskell-dev test --match "/Haskoin.Block/merkle trees/" --seed 12345
haskell-dev test --jobs 4            # limit parallel test processes
haskell-dev docs                     # build Haddock and check comments
haskell-format                       # format tracked Haskell files with Ormolu
```

Packages in the shared Stack plan use Cabal in their Nix development shells. Run `git add -N` on new
sources first. Each package's `haskell-dev.toml` sets its defaults. The
[tools manual](https://github.com/jprupp/tools#haskell-dev) covers overrides.
For a failing test, use its printed path and seed to reproduce it. Check the exit status
and pending tests. Package READMEs describe special test requirements.

Edit `package.yaml` for dependencies and modules. Run `hpack` and commit the generated
`.cabal` file with the change. Keep added lines under 120 characters and fix new Haddock warnings.

Use the [Stack build](README.md#build-with-stack) for benchmarks and releases.
Only the Stack backend of `haskell-dev` shares Stack's default work directory.
Avoid mixing its unoptimised objects with a plain Stack build. For an optimised test run
in a separate directory use `haskell-dev test --stack --release`.
Use [`haskell-release --dry-run`](https://github.com/jprupp/tools#haskell-release) to check a release locally.

The [merge checks](#7-prove-it) cover committed changes, including a Stack build of the tests
and benchmarks. [scripts/merge_feature.py](scripts/merge_feature.py) merges a branch after
the checks pass. Both scripts accept `--help`.

## Nix builds and pins

The [flake](flake.nix) builds from the checked-out packages. [nix/packages.nix](nix/packages.nix)
selects their source files, flags and test programs. [nix/haskell.nix](nix/haskell.nix)
assembles the package set and its checks. Add dependencies missing from the Stack snapshot
to [stack.yaml](stack.yaml) and those missing or too old in nixpkgs to [nix/hackage.nix](nix/hackage.nix).

Run [scripts/check-nix-pins](scripts/check-nix-pins) after changing either build plan.
It reports version differences between Stack and Nix, checks matching Hackage revisions,
and verifies test program versions, node archive hashes and testbed's nixpkgs pin.
The [node recipes](nix/nodes) explain their build flags.

The [binary cache](#binary-cache) serves the Store release, nodes and development dependencies.
[scripts/publish-nix-cache](scripts/publish-nix-cache) uses an umbrella commit whose submodule
commits are already available on GitHub. From the workspace root, check coverage or prepare
a signed directory for separate upload.

```sh
scripts/publish-nix-cache --check --commit COMMIT
scripts/publish-nix-cache --key FILE --out DIR --commit COMMIT
```

Use `--nodes` for the nodes alone. The check needs no signing key. If the cache is unreachable,
the check warns and allows a local build.
See the [Store release procedure](https://github.com/jprupp/haskoin-store/blob/master/docs/development.md#releasing).
