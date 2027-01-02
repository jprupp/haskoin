# Developing Haskoin

This guide explains how any contributor or maintainer can build, test, package (DEB, RPM, and pods), and release
Haskoin using only public open-source repositories — with no private infrastructure assumptions and no requirement
to install Nix, GHCup, Stack, Cabal, or Podman on the machine that drives tests and releases.

The rules of the work are in [AGENTS.md](AGENTS.md) and the skills it lists.

## Public tools

Haskoin's build, test, and release automation relies only on public repositories:

- **[jprupp/haskoin](https://github.com/jprupp/haskoin)** — this umbrella repository (flake, Stack plan, check runner,
  packaging and release scripts, and all package submodules under `repos/`).
- **[jprupp/cells](https://github.com/jprupp/cells)** — the KVM virtual-machine batch runner (`bin/cells`) that
  executes every build, test suite, package build, pod VM test, and release tarball inside cached, isolated VMs.
- **[jprupp/tools](https://github.com/jprupp/tools)** (also checked out at `repos/tools`) — `haskell-dev`,
  `haskell-format`, `haskell-release`, and CI helpers.
- **[jprupp/webtest](https://github.com/jprupp/webtest)** — optional browser/visual check helper (`page-shot`) for
  HTML reports and web interfaces.

## Choosing only what you need

Every artifact and release channel in this repository is **optional and independent**. You do not need to publish to
Hackage, host a DEB/RPM repository, build pods, or run a Nix binary cache if you do not use them — for example, a
corporate team operating Haskoin Store on its own servers can pick just the packaging and verification path that fits
its infrastructure:

| Your goal | What you use | Recommended checks | What you can skip |
|---|---|---|---|
| **Run native `haskoin-store` binary on Linux servers** (no containers, no Nix in production) | Stack build in `cells` VM (`native-store-<distro>` or `stack-build`) | `run merge` + `release-haskoin-store` + `native-store-<distro>` | Pods, DEB/RPM repos, Nix binary cache, Hackage |
| **Run pods / containers from your own OCI registry** | OCI image (`image.tar`) + Quadlet units ([Section 4](#4-building-and-testing-the-pods-optional)) | `run merge` + `pod-ubuntu` / `pod-fedora` / `coreos` / `microos` / `outside` | DEB/RPM repos, Nix binary cache, Hackage |
| **Distribute internal DEB or RPM packages** | `packaging/build` + your own APT/DNF repo or `packaging/repo` ([Section 3](#3-building-deb-and-rpm-packages-optional)) | `packages-build` + `packages-repo` + `packages-install-<target>` + `package-<target>` | Unneeded distro family, pods, Nix cache, Hackage |
| **Deploy with Nix / NixOS (with optional private Nix cache)** | Flake outputs + optional `scripts/publish-nix-cache` ([Section 5](#5-nix-nixos-and-private-binary-caches-optional)) | `nix-checks` + `nixos` / `native-nix-<distro>` | DEB/RPM repos, pods, Hackage |
| **Publish upstream Haskell libraries/apps to Hackage** | `cells_vm.py sdist` + Hackage upload ([Section 6](#6-releasing-on-hackage-optional--maintainers-only)) | Full `run release` (or `run merge` + `release-*` + `nix-checks` for library-only releases) | Pods, DEB/RPM, Nix cache (unless releasing `haskoin-store` deployment artifacts) |

Every check ID in `scripts/run_checks.py list release` can be run individually or as a tailored subset:
`scripts/run_checks.py run release <ID>...` automatically resolves and runs only the prerequisites (`needs`) of the
checks you name.

## 1. Quick start: running everything on `cells` (recommended)

By default, `scripts/run_checks.py` dispatches **all checks** — Stack builds, Nix flake checks, package test suites,
Haddock documentation checks, DEB/RPM package builds and install tests, pod/CoreOS/MicroOS/NixOS/native VM tests,
and benchmarks — inside isolated KVM virtual machines managed by **[cells](https://github.com/jprupp/cells)**.

### Requirements on the client machine

Only four standard tools are needed on the machine you run commands from (no Nix, GHC, GHCup, Stack, Cabal, or Podman):

```sh
# Fedora
sudo dnf install git python3 genisoimage openssh-clients

# Debian / Ubuntu
sudo apt-get update && sudo apt-get install git python3 genisoimage openssh-client
```

Plus the `cells` CLI from [jprupp/cells](https://github.com/jprupp/cells):

1. Set up a `cells` hub and one or more KVM workers following
   [cells/docs/deployment.md](https://github.com/jprupp/cells/blob/master/docs/deployment.md) (a single Linux machine
   with `/dev/kvm` can act as both hub and worker, or you can attach multiple workers so heavy work runs in parallel
   while still falling back cleanly to a single machine if extra workers are offline).
2. Put `bin/cells` on your `PATH` (or at `~/.local/bin/cells`).
   - On the hub itself, `cells` talks directly to `/run/cells/cells.sock`.
   - From another machine, set `CELLS_SSH=user@your-hub` or configure `~/.config/cells/client.toml` as described in
     [jprupp/cells](https://github.com/jprupp/cells#readme).
3. Verify connectivity:

```sh
cells workers
```

### Clone the workspace

```sh
git clone --recurse-submodules https://github.com/jprupp/haskoin.git ~/src/haskoin
cd ~/src/haskoin
```

If you also work on `haskoin-indexer` or `haskoin-wallet`, add their upstream remotes:

```sh
git -C repos/haskoin-indexer remote add tz https://github.com/tzwierzbicki/haskoin-indexer.git
git -C repos/haskoin-wallet remote add tz https://github.com/tzwierzbicki/haskoin-wallet.git
```

### Warm the cached VM layers (once per pin update)

`scripts/cells_vm.py` publishes reusable copy-on-write qcow2 base layers to your `cells` hub so subsequent runs
reuse pre-warmed `/nix/store`, `/stack-root`, and distro build environments instead of compiling from scratch:

```sh
python3 scripts/cells_vm.py warm-base
```

This creates four cached VM images in `cells` (rebuilt only when `flake.lock` or `stack.yaml` changes):

- `haskoin/toolchain-vm-<pinhash>` — Fedora VM with Nix, warm `/nix/store` (from `packages.haskoin.com/nix` and
  `cache.nixos.org`), Stack + GHC + warm `/stack-root`, Podman, `skopeo`, `gnupg2`, `rpm-build`, `dpkg-dev`, `butane`,
  `valkey-server`, and `wrk`.
- `haskoin/stack-vm-{fedora,ubuntu,debian}-<resolver>-v1` — distro-matched Stack build VMs for `native-store-*` and
  `suite-ubuntu`.

You do not have to run `warm-base` manually; `scripts/run_checks.py` builds any missing base layer on demand.

## 2. Running the full test suite

All checks run against **committed** files (commit your branch first). Results and logs are stored under
`.git/run-checks/<state-id>/`.

```sh
# Merge checks (Stack build, all package test suites, Haddock docs for changed packages, script/tool tests)
scripts/run_checks.py run merge

# Full 75-check pre-release battery (everything above plus Nix flake checks, DEB/RPM packages,
# all 18 distribution install VMs, suite-ubuntu, deep model tests, and benchmarks)
scripts/run_checks.py run release

# Run specific checks (and their prerequisites)
scripts/run_checks.py run release test-haskoin-store package-trixie

# Inspect progress or generate reports (text, markdown, html, json)
scripts/run_checks.py report release --format text
scripts/run_checks.py report release --format html --out /tmp/haskoin-report.html
```

During a run, `stack-build` and `dev-build` publish thin per-commit CoW layers (`haskoin/built-stack-<state>` and
`haskoin/built-dev-<state>`) so all downstream `release-*`, `test-*`, `docs-*`, `mirror-model`, `shuffled-listings`,
and benchmark VMs boot in seconds without recompiling.

Every VM manifest sets `min_vcpus = 2` and `avoid_production = "prefer"`, keeping RAM at or below 10 GiB, so the
suite fans out across fast workers when available and still completes (slowly) on a single 2-vCPU hub if workers
are offline.

## 3. Building DEB and RPM packages (optional)

Skip this section if you deploy native binaries, NixOS, or raw OCI containers without OS packages.

One script builds both the **`.deb`** (Debian/Ubuntu) and **`.rpm`** (Fedora) packages for every target listed in
[repos/haskoin-store/packaging/targets](repos/haskoin-store/packaging/targets) (`trixie`, `forky`, `sid`, `resolute`,
`stonking`, `fedora45`, `rawhide`). If your organization only uses Debian/Ubuntu or only uses Fedora, run only the
matching `packages-install-<target>` and `package-<target>` checks and import the generated `.deb` or `.rpm` files
into your existing internal package repository (or host them with `packaging/repo` and `packaging/publish`).

### Via `cells` (no local Nix or Podman required)

```sh
# Build and inspect both .deb and .rpm packages inside toolchain-vm
python3 scripts/cells_vm.py pkg-check packages-build

# Verify offline GPG repository signing, publishing against stand-ins, and release hooks
python3 scripts/cells_vm.py pkg-check packages-repo
python3 scripts/cells_vm.py pkg-check packages-publish
python3 scripts/cells_vm.py pkg-check packages-hooks

# Test add-repo, install, upgrade, remove, and purge for any target (or all 7 via run_checks.py)
python3 scripts/cells_vm.py pkg-check packages-install trixie
python3 scripts/cells_vm.py pkg-check packages-install fedora45
scripts/run_checks.py run release packages-build packages-repo packages-publish packages-hooks \
  packages-install-trixie packages-install-forky packages-install-sid \
  packages-install-resolute packages-install-stonking \
  packages-install-fedora45 packages-install-rawhide
```

Full end-to-end VM install, upgrade, reboot, SELinux, and removal tests for DEB and RPM packages:

```sh
scripts/run_checks.py run release package-trixie package-resolute package-fedora45 outside
```

### Building release packages for publication

See [repos/haskoin-store/docs/packages.md](repos/haskoin-store/docs/packages.md) and
[repos/haskoin-store/packaging/build](repos/haskoin-store/packaging/build). On a machine with Nix and Podman (or
inside `toolchain-vm`), `packaging/build` creates the `.deb` and `.rpm` artifacts, `packaging/repo` builds a signed
APT/RPM repository offline (`--network=none --read-only`), and `packaging/publish` syncs the signed repository to your
own package server (`--to user@your-package-host: --url https://your-package-host/... --key /path/to/gpg-secret-key`):

```sh
repos/haskoin-store/packaging/build --commit HEAD --release VERSION --revision 1 --out /path/to/pkgs
repos/haskoin-store/packaging/publish \
  --key /path/to/repo-signing-key.asc \
  --site /path/to/local-site-mirror \
  --to user@your-package-host: \
  --url https://your-package-host/packages \
  --channel release \
  --add /path/to/pkgs
```

Never commit or upload private signing keys or deployment credentials to the repository.

## 4. Building and testing the pods (optional)

Skip this section if you do not run containerized pods.

The container image (`haskoin-store`, `bitcoind`, `bitcoin-cash-node`, and `valkey`) and Quadlet pod tarballs are
defined in [nix/store/](nix/store/) and built via Nix inside `toolchain-vm` with no local Nix or Podman needed.
To ship the image to your own private registry, load `image.tar` (produced by `nix build '.?submodules=1#image'` or
`cells_vm.py`) with `skopeo copy` / `podman load` and push it to your internal registry.

### Run pod tests via `cells`

Run the whole pod matrix, or pick only the operating system(s) and topology you actually deploy:

```sh
# Full pod matrix (user/system pods, one-line installer, CoreOS, MicroOS, shared Valkey, outside services)
scripts/run_checks.py run release \
  pod-ubuntu pod-fedora install-ubuntu install-tumbleweed \
  coreos microos pod-valkey outside

# Example tailored corporate subset (e.g. Fedora servers with external Valkey/bitcoind only)
scripts/run_checks.py run release pod-fedora outside
```

To inspect what each VM test proves, see [repos/haskoin-store/docs/testing.md](repos/haskoin-store/docs/testing.md).

## 5. Nix, NixOS, and private binary caches (optional)

Skip this section if you do not deploy with Nix or host your own Nix binary cache.

### Test native Nix and NixOS deployments via `cells`

```sh
# All Nix package builds & checks, NixOS module VM, and native Nix installs
scripts/run_checks.py run release \
  nix-checks nixos native-nix-fedora native-nix-ubuntu native-nix-debian

# Or test native Stack binaries without Nix on your target distro(s)
scripts/run_checks.py run release native-store-ubuntu native-store-debian native-store-fedora
```

### Check or build a Nix binary cache (optional)

Checking coverage against the public cache (or your own cache URL via `--published`) requires no local Nix:

```sh
python3 scripts/cells_vm.py check-nix-cache
```

If you operate an internal Nix binary cache (S3, HTTPS static server, Attic, etc.) to avoid recompiling across your
servers, [scripts/publish-nix-cache](scripts/publish-nix-cache) builds and signs a cache directory for separate upload
(never hardcoding credentials or upload hosts):

```sh
scripts/publish-nix-cache --check --commit COMMIT
scripts/publish-nix-cache --key /path/to/nix-cache-secret.key --out /path/to/cache-dir --commit COMMIT
```

## 6. Releasing on Hackage (optional — maintainers only)

Skip this section if you are running a private/corporate build or fork and do not publish packages to Hackage.

Any maintainer authorized on Hackage for the Haskoin packages can release them using only public tools and their own
Hackage credentials — without needing a local Haskell compiler or Nix installation.

### 1. Prepare and verify the release branch

Follow [the release skill](.agents/skills/release/SKILL.md) and
[release-check](.agents/skills/release-check/SKILL.md):

1. Update version numbers in `package.yaml` (regenerate `.cabal` files with `hpack`), `CHANGELOG.md`, pins
   (`flake.lock`, `stack.yaml`, `nix/hackage.nix`), and bounds.
2. Commit and sign every repository (`git commit -S` — GitHub requires signed commits on `jprupp/*` repos except
   `haskoin-indexer` and `haskoin-wallet`).
3. Run the full pre-release battery and verify 75/75 pass:

```sh
scripts/run_checks.py run release
scripts/run_checks.py report release --format text
```

4. Verify Nix binary cache coverage (runs inside `toolchain-vm`, no local Nix needed):

```sh
python3 scripts/cells_vm.py check-nix-cache
```

### 2. Build Hackage source tarballs (`sdist`) in a `cells` VM

Generate the exact Hackage `.tar.gz` release archives without a local GHC/Stack/Cabal install:

```sh
python3 scripts/cells_vm.py sdist --out /tmp/haskoin-sdist \
  bytewise murmur3 nqe secp256k1-haskell sediment statsd-rupp testbed \
  warpy warpy-server haskoin-core haskoin-client haskoin-store
```

For `haskoin-indexer` and `haskoin-wallet` (which maintain their own `stack.yaml` / `.cabal` files), build their
tarballs from their directories or release them with `haskell-release` / `cabal upload`.

### 3. Upload to Hackage

Upload the generated tarballs using your Hackage API token (`HACKAGE_TOKEN`, obtained from
`https://hackage.haskell.org/users/account-management`) in dependency order (`bytewise`, `murmur3`, `nqe`,
`secp256k1-haskell`, `sediment`, `statsd-rupp`, `testbed`, `warpy`, `warpy-server`, `haskoin-core`,
`haskoin-client`, `haskoin-store`, `haskoin-indexer`, `haskoin-wallet`):

```sh
# Dry-run / release candidate upload (drop --candidate or remove /candidates for final publish)
for tb in /tmp/haskoin-sdist/*.tar.gz; do
  curl -f -X POST \
    -H "Authorization: X-ApiKey $HACKAGE_TOKEN" \
    -H "Accept: text/plain" \
    -F "package=@$tb" \
    https://hackage.haskell.org/packages/candidates/
done

# Final release upload (published permanently on Hackage):
for tb in /tmp/haskoin-sdist/*.tar.gz; do
  curl -f -X POST \
    -H "Authorization: X-ApiKey $HACKAGE_TOKEN" \
    -H "Accept: text/plain" \
    -F "package=@$tb" \
    https://hackage.haskell.org/packages/
done
```

On a machine with `repos/tools` on `PATH` and `cabal` installed, you can also use
[`haskell-release --dry-run`](https://github.com/jprupp/tools#haskell-release) and `haskell-release` per package.

See [repos/haskoin-store/docs/development.md](repos/haskoin-store/docs/development.md#releasing) for the Store
container image (`ghcr.io`), GitHub release, and package repository publication steps.

## 7. Signing and GitHub setup

Every commit and tag pushed to `jprupp/*` repositories (except `haskoin-indexer` and `haskoin-wallet`) must be GPG-
or SSH-signed:

```sh
git config --global user.name 'Your Name'
git config --global user.email you@example.com
gpg --list-secret-keys --keyid-format long
git config --global user.signingkey KEY_ID
git config --global commit.gpgsign true
git config --global tag.gpgsign true
git config --global url.git@github.com:jprupp/.pushInsteadOf https://github.com/jprupp/
```

## 8. Optional: local workstation setup (`--local`)

If you also want an interactive local Haskell loop on your workstation (or to pass `--local` to `run_checks.py`),
install Nix with flakes, GHCup/Stack, Podman, `skopeo`, QEMU/KVM, and `repos/tools` on `PATH`:

- **Fedora 45:**
  ```sh
  sudo dnf install git gnupg2 openssh-clients curl python3 rsync util-linux gcc gcc-c++ make xz perl \
      gmp-devel ncurses-compat-libs pkgconf-pkg-config zlib-ng-compat-devel libsecp256k1-devel libasan libubsan \
      nix nix-daemon podman skopeo qemu-system-x86-core qemu-img genisoimage gh glibc-all-langpacks
  sudo systemctl enable --now nix-daemon
  ```
- **Ubuntu 26.04:**
  ```sh
  sudo apt-get update && sudo apt-get install git gnupg openssh-client curl python3 rsync util-linux \
      build-essential xz-utils perl libffi-dev libgmp-dev libncurses-dev pkg-config zlib1g-dev \
      libsecp256k1-dev nix-bin nix-setup-systemd podman uidmap skopeo qemu-system-x86 qemu-utils genisoimage gh
  ```
- **Binary cache** (optional, avoids compiling GHC/dependencies locally):
  ```sh
  awk '$1 == "url" {print "extra-substituters = " $2}
       $1 == "key" {print "extra-trusted-public-keys = " $2}' nix/binary-cache |
    sudo tee -a /etc/nix/nix.conf
  sudo systemctl restart nix-daemon
  ```
- **Tools:** add `repos/tools` to `PATH` and install pinned `ormolu` and `hpack` from the flake:
  ```sh
  export PATH="$PWD/repos/tools:$PATH"
  nix profile add --inputs-from . nixpkgs#ormolu nixpkgs#hpack
  ```
- **Daily local commands** (inside a package directory such as `repos/haskoin-core`):
  ```sh
  haskell-dev build
  haskell-dev test
  haskell-dev docs
  haskell-format
  ```
- Verify a local workstation setup with `scripts/check-dev-machine`, or run checks locally without `cells` using
  `scripts/run_checks.py run merge --local`.
