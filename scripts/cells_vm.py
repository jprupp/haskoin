#!/usr/bin/env python3
"""Run Haskoin builds, tests, packaging, and release helpers inside cached cells VMs.

Zero local Nix, GHCup, Stack, Cabal, Podman, skopeo, GPG, Valkey, or wrk are required on the
submitting host — only git, python3 (stdlib), genisoimage, and bin/cells.

Cached qcow2 layers published to the cells hub:
  haskoin/toolchain-vm-<pinhash>        Fedora 45 VM with Nix (warm /nix/store), Stack + GHC
                                        (warm /stack-root), warm Cabal store, Podman, skopeo,
                                        GPG, rpm-build, dpkg-dev, butane, valkey, wrk.
  haskoin/stack-vm-<distro>-<resolver>  Fedora/Ubuntu/Debian VMs with warm /stack-root for
                                        native-store-* and suite-ubuntu.
  haskoin/built-stack-<state_id>        Per-commit thin CoW layer on toolchain-vm after stack-build.
  haskoin/built-dev-<state_id>          Per-commit thin CoW layer on toolchain-vm after haskell-dev build.
"""

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELEASE_TESTS_D = ROOT / "repos" / "haskoin-store" / "scripts" / "release-tests.d"
if str(RELEASE_TESTS_D) not in sys.path:
    sys.path.insert(0, str(RELEASE_TESTS_D))

import vm  # noqa: E402
from package_bases import distro_of  # noqa: E402

TOOLCHAIN_SCHEMA = "v3"
STACK_VM_SCHEMA = "v3"
TEST_VM_SCHEMA = "v3"

RSYNC_WORKSPACE_SH = r"""
rm -rf /tmp/new-ws
mkdir -p /tmp/new-ws /var/lib/haskoin
tar -xzf /run/job/inputs/workspace.tar.gz -C /tmp/new-ws
chown -R tester:tester /tmp/new-ws
as_tester "rsync -rlpgoD --checksum --delete --exclude='.stack-work*' --exclude='dist-haskell-dev-nix*' --exclude='dist-newstyle*' /tmp/new-ws/ /var/lib/haskoin/"
rm -rf /tmp/new-ws
"""

FAST_BOOT_SH = r"""#!/usr/bin/env bash
set -euo pipefail
# Wait briefly for DHCP when a non-loopback NIC is attached (network="internet"); skip for -nic none.
if ip -o link show | awk -F': ' '{print $2}' | grep -qv '^lo$'; then
  for _ in $(seq 1 60); do
    ip route show default | grep -q . && break
    sleep 0.5
  done
fi
mkdir -p /run/job/inputs
if ! mountpoint -q /run/job/inputs; then
  for _ in $(seq 1 30); do
    if [ -e /dev/disk/by-label/JOB_INPUTS ]; then
      mount -o ro /dev/disk/by-label/JOB_INPUTS /run/job/inputs
      break
    fi
    sleep 0.5
  done
fi
exec bash /run/job/inputs/run.sh
"""

FAST_SERVICE = """[Unit]
Description=Haskoin self-contained VM test job
After=local-fs.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/bin/env bash /usr/local/libexec/cells-job-boot
StandardOutput=journal+console
StandardError=journal+console
TimeoutStartSec=0

[Install]
WantedBy=multi-user.target
"""

PRE_PUBLISH_NETWORK_AND_BOOT = f"""
cat > /usr/local/libexec/cells-job-boot <<'CELLS_BOOT_EOF'
{FAST_BOOT_SH.strip()}
CELLS_BOOT_EOF
chmod 755 /usr/local/libexec/cells-job-boot
cat > /etc/systemd/system/cells-job.service <<'CELLS_SVC_EOF'
{FAST_SERVICE.strip()}
CELLS_SVC_EOF
chmod 644 /etc/systemd/system/cells-job.service
systemctl daemon-reload
systemctl enable cells-job.service
# Ensure child VMs with a fresh random QEMU MAC still get DHCP without cloud-init.
if [ -d /etc/netplan ]; then
  rm -f /etc/netplan/*cloud-init*.yaml
  cat > /etc/netplan/99-cells-dhcp.yaml <<'NP_EOF'
network:
  version: 2
  ethernets:
    all-en:
      match:
        name: "en*"
      dhcp4: true
      optional: true
    all-eth:
      match:
        name: "eth*"
      dhcp4: true
      optional: true
NP_EOF
  chmod 600 /etc/netplan/99-cells-dhcp.yaml
fi
if [ -d /etc/NetworkManager/system-connections ]; then
  rm -f /etc/NetworkManager/system-connections/*
fi
mkdir -p /etc/cloud
touch /etc/cloud/cloud-init.disabled
systemctl disable cloud-init-local cloud-init cloud-config cloud-final 2>/dev/null || true
rm -rf /var/lib/cloud/instances /var/lib/cloud/instance
"""


def cache_root(top=ROOT):
    base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "haskoin-cells"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()


def workspace_state_id(top=ROOT):
    """Short content hash of the committed workspace (matching run_checks.py state semantics)."""
    h = hashlib.sha256()
    h.update(_git(top, "rev-parse", "HEAD^{tree}").encode())
    for line in _git(top, "submodule", "status").splitlines():
        parts = line.split()
        if len(parts) >= 2:
            sub = Path(top) / parts[1]
            h.update(parts[1].encode())
            h.update(_git(sub, "rev-parse", "HEAD^{tree}").encode())
    return h.hexdigest()[:16]


def pin_hash(top=ROOT, schema=TOOLCHAIN_SCHEMA):
    h = hashlib.sha256()
    h.update(schema.encode())
    for name in ("flake.lock", "stack.yaml"):
        h.update(name.encode())
        h.update((Path(top) / name).read_bytes())
    return h.hexdigest()[:12]


def stack_resolver_slug(top=ROOT):
    for line in (Path(top) / "stack.yaml").read_text().splitlines():
        m = re.match(r"^\s*resolver:\s*(\S+)", line)
        if m:
            return re.sub(r"[^a-z0-9._-]+", "-", m.group(1).lower()).strip("._-")
    raise RuntimeError(f"no resolver in {top}/stack.yaml")


def toolchain_vm_ref(top=ROOT):
    return f"haskoin/toolchain-vm-{pin_hash(top)}"


def stack_vm_ref(distro, top=ROOT):
    return f"haskoin/stack-vm-{distro}-{stack_resolver_slug(top)}-{STACK_VM_SCHEMA}"


def test_vm_ref(distro):
    if distro == "debian":
        return f"haskoin/test-vm-debian-forky-{TEST_VM_SCHEMA}"
    return f"haskoin/test-vm-{distro}-{TEST_VM_SCHEMA}"


def built_stack_ref(state_id):
    return f"haskoin/built-stack-{state_id}"


def built_bin_path(distro, top=ROOT):
    sid = workspace_state_id(top)
    return cache_root(top) / "built-bins" / sid / distro / "haskoin-store"


def cached_store_binary(distro, top=ROOT):
    """Return path to pre-built haskoin-store binary from stack-build (fedora) or suite-ubuntu (ubuntu)."""
    p = built_bin_path(distro, top)
    return p if p.is_file() and p.stat().st_size > 0 else None


def nix_store_cache_dir(top=ROOT):
    sid = workspace_state_id(top)
    return cache_root(top) / "nix-store-cache" / sid


def cached_nix_store_cache(top=ROOT):
    """Return path to throwaway-signed local Nix binary cache of packages.x86_64-linux.haskoin-store."""
    d = nix_store_cache_dir(top)
    if (d / "pubkey").is_file() and (d / "repo" / "nix-cache-info").is_file():
        return d
    return None


def built_dev_ref(state_id):
    return f"haskoin/built-dev-{state_id}"


def workspace_tarball(top=ROOT, out_path=None):
    """Pack a clean, self-contained git checkout of top + all 15 submodules into workspace.tar.gz.

    Excludes .stack-work*, dist-*, __pycache__, and .git/run-checks; keeps .git metadata,
    origin/master refs, and all committed working files so git/nix/stack/haskell-dev work in-VM.
    """
    top = Path(top).resolve()
    if out_path is None:
        sid = workspace_state_id(top)
        ws_dir = cache_root(top) / "workspaces"
        ws_dir.mkdir(parents=True, exist_ok=True)
        out_path = ws_dir / f"ws-{sid}.tar.gz"
        with vm.file_lock(ws_dir / f"ws-{sid}.lock"):
            if out_path.exists() and out_path.stat().st_size > 0:
                return out_path
            tmp = out_path.with_suffix(".tmp.tar.gz")
            _build_workspace_tarball(top, tmp)
            tmp.rename(out_path)
        return out_path
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _build_workspace_tarball(top, out_path)
    return out_path


def _build_workspace_tarball(top, out_path):
    """Write top's .git (minus run-checks) + tracked files of top and every submodule to out_path."""
    top = Path(top).resolve()
    submodules = [
        line.split()[1]
        for line in _git(top, "submodule", "status").splitlines()
        if len(line.split()) >= 2
    ]
    skip_git_top = {"run-checks", "COMMIT_EDITMSG", "FETCH_HEAD", "ORIG_HEAD"}
    with tarfile.open(out_path, "w:gz", compresslevel=3) as tf:
        # 1. Root .git directory (contains .git/modules/ for all submodules)
        git_dir = top / ".git"
        for root_dir, dirs, files in os.walk(git_dir):
            rel_root = Path(root_dir).relative_to(top)
            if rel_root == Path(".git"):
                dirs[:] = [d for d in dirs if d not in skip_git_top]
            for d in sorted(dirs):
                p = Path(root_dir) / d
                tf.add(p, arcname=str(p.relative_to(top)), recursive=False)
            for f in sorted(files):
                if rel_root == Path(".git") and f in skip_git_top:
                    continue
                p = Path(root_dir) / f
                tf.add(p, arcname=str(p.relative_to(top)), recursive=False)

        # 2. Tracked working files of root (skip submodule entries, handled below)
        sub_set = set(submodules)
        raw = subprocess.check_output(["git", "-C", str(top), "ls-files", "-z"])
        for entry in raw.split(b"\0"):
            if not entry:
                continue
            rel = entry.decode()
            if rel in sub_set:
                continue
            p = top / rel
            if p.exists() or p.is_symlink():
                tf.add(p, arcname=rel, recursive=False)

        # 3. Each submodule's .git (file pointing into .git/modules/ OR standalone directory) and tracked files
        for sm in submodules:
            sm_path = top / sm
            sm_git = sm_path / ".git"
            if sm_git.is_dir():
                for root_dir, dirs, files in os.walk(sm_git):
                    for d in sorted(dirs):
                        p = Path(root_dir) / d
                        tf.add(p, arcname=str(p.relative_to(top)), recursive=False)
                    for f in sorted(files):
                        p = Path(root_dir) / f
                        tf.add(p, arcname=str(p.relative_to(top)), recursive=False)
            elif sm_git.exists():
                tf.add(sm_git, arcname=f"{sm}/.git", recursive=False)
            sraw = subprocess.check_output(["git", "-C", str(sm_path), "ls-files", "-z"])
            for entry in sraw.split(b"\0"):
                if not entry:
                    continue
                rel = entry.decode()
                p = sm_path / rel
                if p.exists() or p.is_symlink():
                    tf.add(p, arcname=f"{sm}/{rel}", recursive=False)


def _distro_for(name):
    if name == "debian":
        return distro_of("forky")
    return vm.DISTROS[name]


TOOLCHAIN_BUILD_SH = r"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init "build-toolchain-vm"
JOBS=$(nproc)
[ "$JOBS" -ge 1 ] || JOBS=2

step_packages() {
  dnf install -y \
    git curl jq python3 genisoimage podman skopeo gnupg2 rpm-build dpkg-dev fakeroot \
    gcc gcc-c++ make perl pkgconf-pkg-config gmp-devel libsecp256k1-devel zlib-devel \
    ncurses-libs xz findutils diffutils rsync tar gzip bzip2 which iproute procps-ng \
    util-linux openssl ca-certificates nix nix-daemon sudo shadow-utils slirp4netns \
    fuse-overlayfs passt crun catatonit pinentry
  dnf clean all
}

step_nix() {
  cat > /etc/nix/nix.conf <<'EOF'
experimental-features = nix-command flakes
substituters = https://cache.nixos.org/ https://packages.haskoin.com/nix
trusted-public-keys = cache.nixos.org-1:6NCHdD59X431o0gWypbMrAURkbJ16ZPMQFGspcDShjY= packages.haskoin.com-1:CAHD+6SfMfX9ecXXerqQDPUqBn/xLzjcTqecq9eI/eg=
trusted-users = root tester
accept-flake-config = true
fallback = true
sandbox = true
auto-optimise-store = true
max-jobs = 2
cores = 2
EOF
  systemctl disable --now nix-daemon.socket 2>/dev/null || true
  systemctl enable --now nix-daemon.service
  nix store info
}

step_unpack_warm() {
  git config --system --add safe.directory '*'
  rm -rf /var/lib/haskoin
  mkdir -p /var/lib/haskoin
  tar -xzf /run/job/inputs/workspace.tar.gz -C /var/lib/haskoin
  chown -R tester:tester /var/lib/haskoin
}

step_warm_nix_store() {
  mkdir -p /nix/var/nix/gcroots/haskoin-toolchain
  cd /var/lib/haskoin
  # Warm Nix store from packages.haskoin.com/nix + cache.nixos.org
  nix build --max-jobs 2 --cores "$JOBS" --out-link /nix/var/nix/gcroots/haskoin-toolchain/devshell-store \
    '.?submodules=1#devShells.x86_64-linux.haskoin-store.inputDerivation'
  nix build --max-jobs 2 --cores "$JOBS" --out-link /nix/var/nix/gcroots/haskoin-toolchain/devshell-indexer \
    '.?submodules=1#devShells.x86_64-linux.haskoin-indexer.inputDerivation'
  nix build --max-jobs 2 --cores "$JOBS" --out-link /nix/var/nix/gcroots/haskoin-toolchain/devshell-wallet \
    '.?submodules=1#devShells.x86_64-linux.haskoin-wallet.inputDerivation'
  nix build --max-jobs 2 --cores "$JOBS" --out-link /nix/var/nix/gcroots/haskoin-toolchain/valkey \
    '.?submodules=1#valkey'
  nix build --max-jobs 2 --cores "$JOBS" --out-link /nix/var/nix/gcroots/haskoin-toolchain/store \
    '.?submodules=1#haskoin-store'
  nix build --max-jobs 2 --cores "$JOBS" --out-link /nix/var/nix/gcroots/haskoin-toolchain/bitcoind \
    '.?submodules=1#bitcoind'
  nix build --max-jobs 2 --cores "$JOBS" --out-link /nix/var/nix/gcroots/haskoin-toolchain/bchn \
    '.?submodules=1#bitcoin-cash-node'
  nix build --max-jobs 2 --cores "$JOBS" --out-link /nix/var/nix/gcroots/haskoin-toolchain/openapi \
    '.?submodules=1#openapi-validator'
  nix build --max-jobs 2 --cores "$JOBS" --out-link /nix/var/nix/gcroots/haskoin-toolchain/image \
    '.?submodules=1#image'
  nix build --max-jobs 2 --cores "$JOBS" --out-link /nix/var/nix/gcroots/haskoin-toolchain/quadlet-tarballs \
    '.?submodules=1#quadlet-tarballs'
  nix build --max-jobs 2 --cores "$JOBS" --out-link /nix/var/nix/gcroots/haskoin-toolchain/nixos-native-image \
    '.?submodules=1#nixos-native-image'
  nix build --max-jobs 2 --cores "$JOBS" --out-link /nix/var/nix/gcroots/haskoin-toolchain/butane \
    --inputs-from '.?submodules=1' nixpkgs#butane
  nix build --max-jobs 2 --cores "$JOBS" --out-link /nix/var/nix/gcroots/haskoin-toolchain/wrk \
    --inputs-from '.?submodules=1' nixpkgs#wrk
  ln -sfn /nix/var/nix/gcroots/haskoin-toolchain/valkey/bin/valkey-server /usr/local/bin/valkey-server
  ln -sfn /nix/var/nix/gcroots/haskoin-toolchain/butane/bin/butane /usr/local/bin/butane
  ln -sfn /nix/var/nix/gcroots/haskoin-toolchain/wrk/bin/wrk /usr/local/bin/wrk
  cat > /etc/profile.d/haskoin-test-env.sh <<'ENV_EOF'
export TESTBED_NO_SKIP=1
export HASKOIN_TEST_BITCOIND=/nix/var/nix/gcroots/haskoin-toolchain/bitcoind/bin/bitcoind
export HASKOIN_TEST_BITCOIN_CLI=/nix/var/nix/gcroots/haskoin-toolchain/bitcoind/bin/bitcoin-cli
export HASKOIN_TEST_BCHN=/nix/var/nix/gcroots/haskoin-toolchain/bchn/bin/bitcoind
export HASKOIN_TEST_BCHN_CLI=/nix/var/nix/gcroots/haskoin-toolchain/bchn/bin/bitcoin-cli
export HASKOIN_TEST_VALKEY=/nix/var/nix/gcroots/haskoin-toolchain/valkey/bin/valkey-server
export HASKOIN_TEST_OPENAPI_VALIDATOR=/nix/var/nix/gcroots/haskoin-toolchain/openapi/bin/openapi-validator
ENV_EOF
  chmod 644 /etc/profile.d/haskoin-test-env.sh
}

step_warm_stack() {
  git config --system --add safe.directory '*'
  curl -fsSL https://get.haskellstack.org/ | sh -s -- -d /usr/local/bin -f
  mkdir -p /stack-root
  chown -R tester:tester /stack-root
  as_tester "
    set -euo pipefail
    export STACK_ROOT=/stack-root
    cd /var/lib/haskoin
    stack --jobs $JOBS build --test --no-run-tests --bench --no-run-benchmarks
  "
  du -sh /stack-root /var/lib/haskoin/.stack-work
}

step_warm_cabal() {
  # Pre-warm dist-haskell-dev-nix for all workspace packages so dev-build is incremental.
  as_tester "
    set -euo pipefail
    export PATH=/var/lib/haskoin/repos/tools:\$PATH
    for p in __ALL_PKGS__; do
      echo \"=== warm haskell-dev build \$p ===\"
      (cd /var/lib/haskoin/repos/\$p && haskell-dev build)
    done
  "
}

step_warm_podman() {
  # Pre-pull testbed images, all packaging/targets distro images, and pre-bake deb/rpm/repo builder images.
  podman pull -q docker.io/library/busybox:1.37.0
  podman pull -q docker.io/library/debian:stable
  podman pull -q docker.io/library/fedora:45
  while read -r _ _ img _; do
    [ -n "$img" ] || continue
    podman pull -q "$img"
  done < <(grep -v '^#' /var/lib/haskoin/repos/haskoin-store/packaging/targets | grep .)
  mkdir -p /tmp/bake-pkg
  cat > /tmp/bake-pkg/Containerfile.deb <<'EOF'
FROM docker.io/library/debian:stable
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends lintian && rm -rf /var/lib/apt/lists/*
EOF
  cat > /tmp/bake-pkg/Containerfile.rpm <<'EOF'
FROM docker.io/library/fedora:45
RUN dnf install -y -q rpm-build rpmlint rpm-sign systemd-rpm-macros && dnf clean all
EOF
  podman build -q -t localhost/haskoin-pkg-deb:latest -f /tmp/bake-pkg/Containerfile.deb /tmp/bake-pkg
  podman build -q -t localhost/haskoin-pkg-rpm:latest -f /tmp/bake-pkg/Containerfile.rpm /tmp/bake-pkg
  rm -rf /tmp/bake-pkg
  # Pre-build packaging/repo's exact content-hashed Containerfiles so repo checks never build them on the fly.
  local ic=/var/lib/haskoin/repos/haskoin-store/packaging/in-container
  for fam in fedora debian; do
    local cf="$ic/Containerfile.$fam"
    if [ -f "$cf" ]; then
      local tag="localhost/haskoin-packaging-${fam}:$(sha256sum < "$cf" | cut -c1-12)"
      podman build -q -t "$tag" -f "$cf" "$ic"
    fi
  done
  as_tester "
    set -euo pipefail
    podman pull -q docker.io/library/busybox:1.37.0
    podman pull -q docker.io/nixos/nix:2.36.1@sha256:c6d705b3a31501522d4492c4c136d785618a593ea0f30a6be1cbf3e5d8e0fc90
  "
}

step_finalize() {
  rm -rf /var/lib/apt/lists/* /stack-root/programs/x86_64-linux/*.tar.* /stack-root/pantry/hackage/*.tar* /tmp/* /var/tmp/*
  command -v dnf >/dev/null && dnf clean all || true
  chown -R tester:tester /var/lib/haskoin /stack-root
  __PRE_PUBLISH__
  fstrim -av || true
}

job_step "install system packages and nix" step_packages
job_step "configure nix-daemon" step_nix
job_step "unpack workspace" step_unpack_warm
job_step "warm /nix/store from binary cache" step_warm_nix_store
job_step "install stack and warm /stack-root and .stack-work" step_warm_stack
job_step "warm haskell-dev builds across all packages" step_warm_cabal
job_step "pre-bake deb/rpm builder images and testbed images" step_warm_podman
job_step "finalize image for cache publish" step_finalize
JOB_PUBLISH_CLEAN=1
job_finish
"""


STACK_VM_BUILD_SH = r"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
DISTRO="__DISTRO__"
job_init "build-stack-vm-${DISTRO}"
JOBS=$(nproc)
[ "$JOBS" -ge 1 ] || JOBS=2

step_packages() {
  if command -v apt-get >/dev/null; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -q
    local extra=""
    if [ "$DISTRO" = "ubuntu" ]; then
      extra="podman jq python3 gnupg netbase bzip2 unzip sudo catatonit fuse-overlayfs uidmap slirp4netns crun libffi-dev libnuma-dev libtinfo-dev libncurses-dev"
    fi
    apt-get install -y --no-install-recommends \
      ca-certificates curl g++ gcc git gnupg libc6-dev libffi-dev libgmp-dev libsecp256k1-dev \
      libtinfo6 make perl pkg-config rsync xz-utils zlib1g-dev $extra
  else
    dnf install -y \
      curl findutils gcc gcc-c++ git-core gmp-devel libsecp256k1-devel make ncurses-libs \
      perl pkgconf-pkg-config rsync xz zlib-devel tar gzip
  fi
}

step_warm_stack() {
  git config --system --add safe.directory '*'
  curl -fsSL https://get.haskellstack.org/ | sh -s -- -d /usr/local/bin -f
  rm -rf /var/lib/haskoin
  mkdir -p /var/lib/haskoin /stack-root
  tar -xzf /run/job/inputs/workspace.tar.gz -C /var/lib/haskoin
  chown -R tester:tester /var/lib/haskoin /stack-root
  local target="haskoin-store:exe:haskoin-store"
  local extra_flags=""
  if [ "$DISTRO" = "ubuntu" ]; then
    target="haskoin-store"
    extra_flags="--test --no-run-tests"
  fi
  as_tester "
    set -euo pipefail
    export STACK_ROOT=/stack-root
    cd /var/lib/haskoin/repos/haskoin-store
    stack --no-nix --install-ghc --jobs $JOBS build $extra_flags $target
  "
  du -sh /stack-root /var/lib/haskoin/.stack-work
}

step_finalize() {
  rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/* /stack-root/programs/x86_64-linux/*.tar.* \
    /stack-root/pantry/hackage/*.tar* /tmp/* /var/tmp/*
  command -v dnf >/dev/null && dnf clean all || true
  chown -R tester:tester /var/lib/haskoin /stack-root
  __PRE_PUBLISH__
  fstrim -av || true
}

job_step "install distro build packages" step_packages
job_step "install stack and warm /stack-root and .stack-work" step_warm_stack
job_step "finalize image for cache publish" step_finalize
JOB_PUBLISH_CLEAN=1
job_finish
"""


TEST_VM_BUILD_SH = r"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
DISTRO="__DISTRO__"
job_init "build-test-vm-${DISTRO}"

step_packages() {
  if [ "$DISTRO" = "fedora" ]; then
    dnf install -y \
      podman passt curl jq valkey acl firewalld policycoreutils-python-utils \
      libsecp256k1 gmp python3 ca-certificates
    systemctl disable --now valkey firewalld 2>/dev/null || true
    podman pull -q registry.fedoraproject.org/fedora-minimal:45
    as_tester "podman pull -q registry.fedoraproject.org/fedora-minimal:45"
    dnf clean all
  else
    export DEBIAN_FRONTEND=noninteractive
    cat > /etc/apt/apt.conf.d/99-fast-test <<'APT_EOF'
Acquire::Languages "none";
Acquire::ForceIPv4 "true";
Acquire::Retries "3";
APT_EOF
    for f in /etc/apt/sources.list.d/*.sources; do
      [ -f "$f" ] && sed -i 's/^Types: deb deb-src$/Types: deb/' "$f"
    done
    [ -f /etc/apt/sources.list ] && sed -i '/^deb-src /d' /etc/apt/sources.list || true
    apt-get update -q
    apt-get install -y \
      podman catatonit passt uidmap fuse-overlayfs slirp4netns curl jq valkey-server \
      libsecp256k1-dev libgmp10 python3 ca-certificates gnupg
    systemctl disable --now valkey-server 2>/dev/null || true
    rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*
  fi
}

step_finalize() {
  __PRE_PUBLISH__
  fstrim -av || true
}

job_step "install clean distro test prerequisites (no haskoin-store)" step_packages
job_step "finalize fast-boot image for cache publish" step_finalize
JOB_PUBLISH_CLEAN=1
job_finish
"""


def ensure_test_vm(distro_name, top=ROOT):
    """Fast-boot distro base layer with OS prerequisites pre-installed (zero haskoin-store packages)."""
    top = Path(top).resolve()
    ref = test_vm_ref(distro_name)
    cdir = cache_root(top)
    with vm.file_lock(cdir / f"build-{ref.replace('/', '_')}.lock"):
        if ref in vm.cells_cache_refs():
            vm.log(f"test VM {ref}: cached in cells")
            return ref
        distro = _distro_for(distro_name)
        base_img = vm.ensure_distro_image(distro, cdir)
        run_dir = vm.unique_run_dir(cdir, f"build-test-vm-{distro_name}")
        seed_iso = vm.make_cloud_init_seed(distro, run_dir)
        script = (TEST_VM_BUILD_SH
                  .replace("__DISTRO__", distro_name)
                  .replace("__PRE_PUBLISH__", PRE_PUBLISH_NETWORK_AND_BOOT))
        inputs_iso = vm.stage_inputs(run_dir, script, {})
        rc = vm.run_vm_job_cells(
            base_img, run_dir, cpus=4, memory=6, disk_size="50G",
            seed_iso=seed_iso, inputs_iso=inputs_iso, timeout=3600,
            name=f"build-test-vm-{distro_name}", network="internet", min_vcpus=2,
            publish_cache=ref,
        )
        if rc != 0:
            raise RuntimeError(f"building {ref} failed (rc={rc})")
        return ref


def ensure_toolchain_vm(top=ROOT, ws_tar=None):
    top = Path(top).resolve()
    ref = toolchain_vm_ref(top)
    cdir = cache_root(top)
    with vm.file_lock(cdir / f"build-{ref.replace('/', '_')}.lock"):
        cached = vm.cells_cache_refs()
        if ref in cached:
            vm.log(f"toolchain VM {ref}: cached in cells")
            return ref
        ws = Path(ws_tar) if ws_tar else workspace_tarball(top)
        prev_ref = f"haskoin/toolchain-vm-{pin_hash(top, schema='v3')}"
        if prev_ref in cached:
            vm.log(f"toolchain VM {ref}: upgrading incrementally from {prev_ref}")
            upgrade_script = r"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init "upgrade-toolchain-vm"
JOBS=$(nproc)
[ "$JOBS" -ge 1 ] || JOBS=2

step_warm_nixos() {
  systemctl start nix-daemon.service || true
  rm -rf /tmp/ws-warm
  mkdir -p /tmp/ws-warm /nix/var/nix/gcroots/haskoin-toolchain
  tar -xzf /run/job/inputs/workspace.tar.gz -C /tmp/ws-warm
  cd /tmp/ws-warm
  nix build --max-jobs 2 --cores "$JOBS" --print-build-logs \
    --out-link /nix/var/nix/gcroots/haskoin-toolchain/nixos-native-image \
    '.?submodules=1#nixos-native-image'
  cd /
  rm -rf /tmp/ws-warm
  fstrim -av || true
}

job_step "warm nixos-native-image closure on top of v3 toolchain layer" step_warm_nixos
JOB_PUBLISH_CLEAN=1
job_finish
"""
            rc = run_cached_vm(
                prev_ref, "upgrade-toolchain-vm", upgrade_script, {"workspace.tar.gz": ws},
                cpus=8, memory=8, disk_size="60G", network="internet", timeout=7200,
                publish_cache=ref, top=top, priority=100,
            )
            if rc != 0:
                raise RuntimeError(f"upgrading {ref} from {prev_ref} failed (rc={rc})")
            return ref
        distro = _distro_for("fedora")
        base_img = vm.ensure_distro_image(distro, cdir)
        run_dir = vm.unique_run_dir(cdir, "build-toolchain-vm")
        seed_iso = vm.make_cloud_init_seed(distro, run_dir)
        pkgs = re.findall(r"^\s*-\s+repos/(\S+)", (top / "stack.yaml").read_text(), re.M)
        script = (TOOLCHAIN_BUILD_SH
                  .replace("__ALL_PKGS__", " ".join(pkgs))
                  .replace("__PRE_PUBLISH__", PRE_PUBLISH_NETWORK_AND_BOOT))
        inputs_iso = vm.stage_inputs(run_dir, script, {"workspace.tar.gz": ws})
        rc = vm.run_vm_job_cells(
            base_img, run_dir, cpus=6, memory=8, disk_size="60G",
            seed_iso=seed_iso, inputs_iso=inputs_iso, timeout=10800,
            name="build-toolchain-vm", network="internet", min_vcpus=2,
            publish_cache=ref,
        )
        if rc != 0:
            raise RuntimeError(f"building {ref} failed (rc={rc})")
        return ref


def ensure_stack_vm(distro_name, top=ROOT, ws_tar=None):
    top = Path(top).resolve()
    ref = stack_vm_ref(distro_name, top)
    cdir = cache_root(top)
    with vm.file_lock(cdir / f"build-{ref.replace('/', '_')}.lock"):
        if ref in vm.cells_cache_refs():
            vm.log(f"stack VM {ref}: cached in cells")
            return ref
        ws = Path(ws_tar) if ws_tar else workspace_tarball(top)
        distro = _distro_for(distro_name)
        base_img = vm.ensure_distro_image(distro, cdir)
        run_dir = vm.unique_run_dir(cdir, f"build-stack-vm-{distro_name}")
        seed_iso = vm.make_cloud_init_seed(distro, run_dir)
        script = (STACK_VM_BUILD_SH
                  .replace("__DISTRO__", distro_name)
                  .replace("__PRE_PUBLISH__", PRE_PUBLISH_NETWORK_AND_BOOT))
        inputs_iso = vm.stage_inputs(run_dir, script, {"workspace.tar.gz": ws})
        rc = vm.run_vm_job_cells(
            base_img, run_dir, cpus=4, memory=8, disk_size="50G",
            seed_iso=seed_iso, inputs_iso=inputs_iso, timeout=10800,
            name=f"build-stack-vm-{distro_name}", network="internet", min_vcpus=2,
            publish_cache=ref,
        )
        if rc != 0:
            raise RuntimeError(f"building {ref} failed (rc={rc})")
        return ref


def run_cached_vm(image_ref, name, script, extra_files=None, cpus=4, memory=8, disk_size="60G",
                  network="none", timeout=7200, outputs_dir=None, publish_cache=None, top=ROOT,
                  priority=None, min_vcpus=None):
    """Boot a cached fast-boot VM (no seed.iso needed — cells-job.service is pre-enabled)."""
    cdir = cache_root(top)
    run_dir = vm.unique_run_dir(cdir, name)
    inputs_iso = vm.stage_inputs(run_dir, script, extra_files or {})
    return vm.run_vm_job_cells(
        f"cache:{image_ref}", run_dir, cpus=cpus, memory=memory, disk_size=disk_size,
        seed_iso=None, inputs_iso=inputs_iso, timeout=timeout, name=name,
        network=network, min_vcpus=min_vcpus if min_vcpus is not None else min(2, cpus),
        outputs_dir=outputs_dir, publish_cache=publish_cache, priority=priority,
    )


def ensure_built_stack_vm(top=ROOT, ws_tar=None, force=False):
    top = Path(top).resolve()
    sid = workspace_state_id(top)
    ref = built_stack_ref(sid)
    cdir = cache_root(top)
    bin_dst = built_bin_path("fedora", top)
    with vm.file_lock(cdir / f"build-{ref.replace('/', '_')}.lock"):
        if not force and ref in vm.cells_cache_refs() and bin_dst.is_file():
            vm.log(f"built stack VM {ref}: cached in cells")
            return ref
        base_ref = ensure_toolchain_vm(top, ws_tar=ws_tar)
        ws = Path(ws_tar) if ws_tar else workspace_tarball(top)
        script = f"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init "stack-build"
JOBS=$(nproc)
[ "$JOBS" -ge 1 ] || JOBS=2

step_build() {{
{RSYNC_WORKSPACE_SH}
  mkdir -p /tmp/bout
  chown tester:tester /tmp/bout
  as_tester "
    set -euo pipefail
    export STACK_ROOT=/stack-root
    cd /var/lib/haskoin
    stack --jobs $JOBS build --test --no-run-tests --bench --no-run-benchmarks
    stack --jobs $JOBS build --test --no-run-tests --bench --no-run-benchmarks --copy-bins --local-bin-path /tmp/bout haskoin-store:exe:haskoin-store
  "
  job_emit_outputs /tmp/bout
}}

job_step "stack build --test --no-run-tests --bench --no-run-benchmarks" step_build
JOB_PUBLISH_CLEAN=1
job_finish
"""
        tmp_out = Path(tempfile.mkdtemp(prefix="stack-bin-", dir=cdir))
        try:
            rc = run_cached_vm(
                base_ref, "stack-build", script, {"workspace.tar.gz": ws},
                cpus=6, memory=8, disk_size="60G", network="internet", timeout=7200,
                outputs_dir=tmp_out, publish_cache=ref, top=top, priority=100,
            )
            if rc != 0:
                raise RuntimeError(f"stack-build VM failed (rc={rc})")
            built = tmp_out / "haskoin-store"
            if built.is_file():
                bin_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(built, bin_dst)
                bin_dst.chmod(0o755)
            return ref
        finally:
            shutil.rmtree(tmp_out, ignore_errors=True)


def ensure_built_dev_vm(top=ROOT, ws_tar=None, force=False):
    top = Path(top).resolve()
    sid = workspace_state_id(top)
    ref = built_dev_ref(sid)
    cdir = cache_root(top)
    with vm.file_lock(cdir / f"build-{ref.replace('/', '_')}.lock"):
        if not force and ref in vm.cells_cache_refs():
            vm.log(f"built dev VM {ref}: cached in cells")
            return ref
        base_ref = ensure_toolchain_vm(top, ws_tar=ws_tar)
        ws = Path(ws_tar) if ws_tar else workspace_tarball(top)
        pkgs = re.findall(r"^\s*-\s+repos/(\S+)", (top / "stack.yaml").read_text(), re.M)
        pkg_list = " ".join(shlex.quote(p) for p in pkgs)
        script = f"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init "dev-build"
JOBS=$(nproc)
[ "$JOBS" -ge 1 ] || JOBS=2

step_build() {{
{RSYNC_WORKSPACE_SH}
  as_tester "
    set -euo pipefail
    export PATH=/var/lib/haskoin/repos/tools:\\$PATH
    for p in {pkg_list}; do
      echo \\"=== haskell-dev build \\$p ===\\"
      (cd /var/lib/haskoin/repos/\\$p && haskell-dev build)
    done
  "
}}

job_step "haskell-dev build all packages" step_build
JOB_PUBLISH_CLEAN=1
job_finish
"""
        rc = run_cached_vm(
            base_ref, "dev-build", script, {"workspace.tar.gz": ws},
            cpus=4, memory=8, disk_size="60G", network="internet", timeout=7200,
            publish_cache=ref, top=top, priority=100,
        )
        if rc != 0:
            raise RuntimeError(f"dev-build VM failed (rc={rc})")
        return ref


def run_built_command(layer, folder, command, name, cpus=4, memory=6, network="none",
                      with_valkey=False, timeout=5400, top=ROOT):
    top = Path(top).resolve()
    extra = None
    sync_ws = ""
    if layer == "stack":
        img_ref = ensure_built_stack_vm(top)
    elif layer == "dev":
        img_ref = ensure_built_dev_vm(top)
    elif layer == "toolchain":
        img_ref = ensure_toolchain_vm(top)
        extra = {"workspace.tar.gz": workspace_tarball(top)}
        sync_ws = RSYNC_WORKSPACE_SH
    else:
        raise ValueError(f"unknown layer: {layer}")

    valkey_setup = ""
    if with_valkey:
        valkey_setup = """
  mkdir -p /tmp/valkey-bench
  /usr/local/bin/valkey-server --port 6379 --bind 127.0.0.1 --dir /tmp/valkey-bench \\
    --save "" --appendonly no --maxmemory 2gb --maxmemory-policy volatile-lru \\
    --daemonize yes --loglevel warning
"""
    folder_q = shlex.quote(folder)
    redis_line = "export REDIS_URL=redis://127.0.0.1:6379\n" if with_valkey else ""
    inner_script = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'export PATH="/var/lib/haskoin/repos/tools:/usr/local/bin:$PATH"\n'
        "export STACK_ROOT=/stack-root\n"
        'export HASKOIN_VM_JOBS=$(nproc)\n'
        '[ "$HASKOIN_VM_JOBS" -ge 1 ] || export HASKOIN_VM_JOBS=2\n'
        f"{redis_line}"
        f"cd /var/lib/haskoin/{folder_q}\n"
        f"{command}\n"
    )
    script = f"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init {shlex.quote(name)}

step_run() {{
{valkey_setup}
{sync_ws}
  cat > /tmp/run-tester.sh <<'HASKOIN_TESTER_CMD_EOF'
{inner_script}HASKOIN_TESTER_CMD_EOF
  chmod 755 /tmp/run-tester.sh
  as_tester "bash /tmp/run-tester.sh"
}}

job_step {shlex.quote(name)} step_run
job_finish
"""
    return run_cached_vm(
        img_ref, name, script, extra, cpus=cpus, memory=memory, disk_size="60G",
        network=network, timeout=timeout, top=top, priority=75,
    )


def run_nix_checks_vm(top=ROOT):
    """Run nix flake check across 2 parallel VMs: haskoin-store check on 8 vCPU, rest on 6 vCPU.

    Also exports a small throwaway-signed local Nix cache of packages.x86_64-linux.haskoin-store
    so build-nixos-native-image and native-nix-* reuse the verified build without recompiling.
    """
    top = Path(top).resolve()
    base_ref = ensure_toolchain_vm(top)
    ws = workspace_tarball(top)
    cache_dst = nix_store_cache_dir(top)
    store_script = r"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init "nix-checks-store"
JOBS=$(nproc)
[ "$JOBS" -ge 1 ] || JOBS=2

step_check() {
  mkdir -p /nix/var/nix/builds
  mount -t tmpfs -o size=10G,mode=0755 tmpfs /nix/var/nix/builds || true
  systemctl start nix-daemon.service || true
  rm -rf /var/lib/haskoin /tmp/nix-emit
  mkdir -p /var/lib/haskoin /tmp/nix-emit
  tar -xzf /run/job/inputs/workspace.tar.gz -C /var/lib/haskoin
  chown -R tester:tester /var/lib/haskoin /tmp/nix-emit
  cat > /tmp/run-nix-store.sh <<HASKOIN_NIX_EOF
#!/usr/bin/env bash
set -euo pipefail
cd /var/lib/haskoin
nix build --option build-dir /nix/var/nix/builds --max-jobs 1 --cores ${JOBS} --print-build-logs --no-link '.?submodules=1#checks.x86_64-linux.haskoin-store' '.?submodules=1#checks.x86_64-linux.image-contents'
store_out=\$(nix build --option build-dir /nix/var/nix/builds --max-jobs 1 --cores ${JOBS} --no-link --print-out-paths '.?submodules=1#haskoin-store' | tail -n 1)
mkdir -p /tmp/local-cache/repo /tmp/art/out
nix key generate-secret --key-name local-test-cache-1 > /tmp/local-cache.sec
nix key convert-secret-to-public < /tmp/local-cache.sec > /tmp/local-cache/pubkey
nix copy --to "file:///tmp/local-cache/repo?secret-key=/tmp/local-cache.sec&compression=none" "\$store_out"
tar -C /tmp/local-cache -cf /tmp/nix-emit/nix-store-cache.tar .
nix build --option build-dir /nix/var/nix/builds --max-jobs 2 --cores ${JOBS} '.?submodules=1#image' --out-link /tmp/art/image
nix build --option build-dir /nix/var/nix/builds --max-jobs 2 --cores ${JOBS} '.?submodules=1#quadlet-tarballs' --out-link /tmp/art/quadlet-tarballs
/tmp/art/image > /tmp/art/out/image.tar
cp /tmp/art/quadlet-tarballs/haskoin-store-quadlet-*.tar.gz /tmp/art/out/
/usr/local/bin/butane --strict < /var/lib/haskoin/repos/haskoin-store/coreos/haskoin-btcreg.bu > /tmp/art/out/example.ign
tar -C /tmp/art/out -cf /tmp/nix-emit/pod-artifacts.tar .
HASKOIN_NIX_EOF
  chmod 755 /tmp/run-nix-store.sh
  as_tester "bash /tmp/run-nix-store.sh"
  job_emit_outputs /tmp/nix-emit
}

job_step "nix build checks.x86_64-linux.haskoin-store" step_check
job_finish
"""
    rest_script = r"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init "nix-checks-rest"
JOBS=$(nproc)
[ "$JOBS" -ge 1 ] || JOBS=2

step_check() {
  mkdir -p /nix/var/nix/builds
  mount -t tmpfs -o size=8G,mode=0755 tmpfs /nix/var/nix/builds || true
  systemctl start nix-daemon.service || true
  rm -rf /var/lib/haskoin
  mkdir -p /var/lib/haskoin
  tar -xzf /run/job/inputs/workspace.tar.gz -C /var/lib/haskoin
  chown -R tester:tester /var/lib/haskoin
  cat > /tmp/run-nix-rest.sh <<HASKOIN_NIX_EOF
#!/usr/bin/env bash
set -euo pipefail
cd /var/lib/haskoin
attrs=\$(nix eval --json '.?submodules=1#checks.x86_64-linux' --apply 'x: builtins.filter (n: n != "haskoin-store" && n != "image-contents") (builtins.attrNames x)' | jq -r '.[]')
targets=()
for a in \$attrs; do
  targets+=(".?submodules=1#checks.x86_64-linux.\$a")
done
nix build --option build-dir /nix/var/nix/builds --max-jobs 4 --cores 4 --print-build-logs --keep-going --no-link "\${targets[@]}"
HASKOIN_NIX_EOF
  chmod 755 /tmp/run-nix-rest.sh
  as_tester "bash /tmp/run-nix-rest.sh"
}

job_step "nix flake check (schema + all non-store checks)" step_check
job_finish
"""
    cdir = cache_root(top)
    tmp_out = Path(tempfile.mkdtemp(prefix="nix-store-cache-", dir=cdir))
    # Spread nix-checks-store and nix-checks-rest onto separate hosts without stalling behind
    # 2x 4-vCPU jobs on xps (18 - 8 = 10 >= 10), while degrading gracefully on a single small host.
    nix_cpus, nix_min_vcpus = 10, 4
    try:
        w = subprocess.run([vm.cells_bin(), "workers"], capture_output=True, text=True, timeout=10)
        up_big = sum(1 for line in w.stdout.splitlines()
                     if line.split()[:2] in (["xps", "UP"], ["white", "UP"]))
        if up_big >= 2:
            nix_cpus, nix_min_vcpus = 10, 10
    except Exception:
        pass
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            f_store = ex.submit(
                run_cached_vm, base_ref, "nix-checks-store", store_script, {"workspace.tar.gz": ws},
                cpus=nix_cpus, memory=12, disk_size="60G", network="internet", timeout=7200,
                outputs_dir=tmp_out, top=top, priority=100, min_vcpus=nix_min_vcpus,
            )
            f_rest = ex.submit(
                run_cached_vm, base_ref, "nix-checks-rest", rest_script, {"workspace.tar.gz": ws},
                cpus=nix_cpus, memory=10, disk_size="60G", network="internet", timeout=7200,
                top=top, priority=95, min_vcpus=nix_min_vcpus,
            )
            rc_store = f_store.result()
            rc_rest = f_rest.result()
        tar_out = tmp_out / "nix-store-cache.tar"
        if rc_store == 0 and tar_out.is_file():
            tmp_dst = cache_dst.with_name(cache_dst.name + ".tmp")
            shutil.rmtree(tmp_dst, ignore_errors=True)
            tmp_dst.mkdir(parents=True, exist_ok=True)
            subprocess.run(["tar", "-C", str(tmp_dst), "-xf", str(tar_out)], check=True)
            shutil.rmtree(cache_dst, ignore_errors=True)
            cache_dst.parent.mkdir(parents=True, exist_ok=True)
            tmp_dst.rename(cache_dst)
        pod_tar = tmp_out / "pod-artifacts.tar"
        if rc_store == 0 and pod_tar.is_file():
            store = top / "repos" / "haskoin-store"
            pkey = hashlib.sha256(
                (_git(store, "rev-parse", "HEAD^{tree}") + (top / "flake.lock").read_text()).encode()
            ).hexdigest()[:16]
            pdir = cdir / "pod-artifacts"
            pdir.mkdir(parents=True, exist_ok=True)
            pdest = pdir / pkey
            with vm.file_lock(pdir / f"{pkey}.lock"):
                pdest.mkdir(parents=True, exist_ok=True)
                subprocess.run(["tar", "-C", str(pdest), "-xf", str(pod_tar)], check=True)
                (pdest / "READY").write_text(pkey + "\n")
        return 0 if (rc_store == 0 and rc_rest == 0) else 1
    finally:
        shutil.rmtree(tmp_out, ignore_errors=True)


def run_batch_vm(layer, spec_path, out_dir, name, cpus=4, memory=6, network="none",
                 parallel=1, with_valkey=False, timeout=3600, top=ROOT):
    """Run multiple checks inside ONE built-stack, built-dev, or toolchain VM and collect per-check logs + rcs."""
    top = Path(top).resolve()
    extra = {"batch-spec.json": Path(spec_path)}
    sync_ws = ""
    if layer == "stack":
        img_ref = ensure_built_stack_vm(top)
    elif layer == "dev":
        img_ref = ensure_built_dev_vm(top)
    elif layer == "toolchain":
        img_ref = ensure_toolchain_vm(top)
        extra["workspace.tar.gz"] = workspace_tarball(top)
        sync_ws = RSYNC_WORKSPACE_SH
    else:
        raise ValueError(f"unknown layer: {layer}")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    valkey_setup = ""
    if with_valkey:
        valkey_setup = """
  mkdir -p /tmp/valkey-bench
  /usr/local/bin/valkey-server --port 6379 --bind 127.0.0.1 --dir /tmp/valkey-bench \\
    --save "" --appendonly no --maxmemory 2gb --maxmemory-policy volatile-lru \\
    --daemonize yes --loglevel warning
"""
    bench_build = ""
    bench_env = ""
    if layer == "toolchain" and name == "batch-bench":
        bench_build = r"""
  cat > /tmp/build-bench.sh <<'HASKOIN_BENCH_BUILD_EOF'
#!/usr/bin/env bash
set -euo pipefail
cd /var/lib/haskoin/repos/haskoin-store
nix develop --accept-flake-config '/var/lib/haskoin?submodules=1#haskoin-store' --command \
  cabal build --builddir=/tmp/bench-dist -O2 -j"$(nproc)" haskoin-store:bench:haskoin-store-bench
bin=$(find /tmp/bench-dist -type f -name haskoin-store-bench -executable | head -n 1)
[ -n "$bin" ] && ln -sfn "$bin" /tmp/haskoin-store-bench
HASKOIN_BENCH_BUILD_EOF
  chmod 755 /tmp/build-bench.sh
  as_tester "bash /tmp/build-bench.sh"
"""
        bench_env = '"BIN": "/tmp/haskoin-store-bench",'
    redis_env = '"REDIS_URL": "redis://127.0.0.1:6379",' if with_valkey else ""
    runner_py = f"""#!/usr/bin/env python3
import concurrent.futures, json, os, subprocess, sys, time
from pathlib import Path

spec = json.loads(Path("/run/job/inputs/batch-spec.json").read_text())
out = Path("/tmp/batch-out")
out.mkdir(parents=True, exist_ok=True)
results = {{}}
par = max(1, min({int(parallel)}, os.cpu_count() or 1))
jobs = str(max(1, (os.cpu_count() or 2) // par))
base_env = {{
    **os.environ,
    "PATH": "/var/lib/haskoin/repos/tools:/usr/local/bin:" + os.environ.get("PATH", ""),
    "STACK_ROOT": "/stack-root",
    "HASKOIN_VM_JOBS": jobs,
    {redis_env}
    {bench_env}
}}

def run_one(item):
    cid = item["id"]
    folder = Path("/var/lib/haskoin") / item["folder"]
    cmd = item["command"]
    log_path = out / f"{{cid}}.log"
    t0 = time.monotonic()
    print(f"--- batch item start: {{cid}} ---", flush=True)
    with open(log_path, "wb") as lf:
        p = subprocess.run(["bash", "--norc", "-c", cmd], cwd=folder, env=base_env, stdout=lf, stderr=subprocess.STDOUT)
    sec = round(time.monotonic() - t0)
    status = "PASS" if p.returncode == 0 else f"FAIL(rc={{p.returncode}})"
    print(f"--- batch item done: {{cid}}: {{status}} ({{sec}}s) ---", flush=True)
    return cid, {{"rc": p.returncode, "seconds": sec}}

with concurrent.futures.ThreadPoolExecutor(max_workers=par) as ex:
    for cid, res in ex.map(run_one, spec):
        results[cid] = res

(out / "results.json").write_text(json.dumps(results, indent=2))
"""
    script = f"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init {shlex.quote(name)}

step_batch() {{
{valkey_setup}
{sync_ws}
{bench_build}
  rm -rf /tmp/batch-out /tmp/batch-emit
  mkdir -p /tmp/batch-out /tmp/batch-emit
  chown tester:tester /tmp/batch-out
  cat > /tmp/run-batch.py <<'HASKOIN_BATCH_PY_EOF'
{runner_py}HASKOIN_BATCH_PY_EOF
  chmod 755 /tmp/run-batch.py
  as_tester "python3 /tmp/run-batch.py"
  tar -C /tmp/batch-out -czf /tmp/batch-emit/batch.tar.gz .
  job_emit_outputs /tmp/batch-emit
}}

job_step {shlex.quote(name)} step_batch
job_finish
"""
    tmp_out = Path(tempfile.mkdtemp(prefix=f"{name}-", dir=out_dir.parent))
    try:
        rc = run_cached_vm(
            img_ref, name, script, extra,
            cpus=cpus, memory=memory, disk_size="60G", network=network, timeout=timeout,
            outputs_dir=tmp_out, top=top, priority=80,
        )
        if rc != 0:
            return rc
        subprocess.run(["tar", "-C", str(out_dir), "-xzf", str(tmp_out / "batch.tar.gz")], check=True)
        return 0
    finally:
        shutil.rmtree(tmp_out, ignore_errors=True)


def run_pkg_batch_vm(spec_path, out_dir, name, cpus=4, memory=6, parallel=4, timeout=3600, top=ROOT):
    """Run multiple packaging/check items (install/publish/hooks) concurrently inside ONE toolchain-vm."""
    top = Path(top).resolve()
    cdir = cache_root(top)
    store = top / "repos" / "haskoin-store"
    sha = _git(store, "rev-parse", "HEAD")
    work_tar = cdir / "packaging-check" / sha / "pkg-work.tar.gz"
    if not work_tar.exists():
        raise RuntimeError(f"missing {work_tar}: run packages-build/packages-repo first")
    base_ref = ensure_toolchain_vm(top)
    ws = workspace_tarball(top)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    runner_py = f"""#!/usr/bin/env python3
import concurrent.futures, json, os, shlex, subprocess, time
from pathlib import Path

spec = json.loads(Path("/run/job/inputs/batch-spec.json").read_text())
out = Path("/tmp/batch-out")
out.mkdir(parents=True, exist_ok=True)
par = max(1, min({int(parallel)}, os.cpu_count() or 2))
env = {{**os.environ, "HASKOIN_CONTAINER_BACKEND": "local"}}
results = {{}}

def run_one(item):
    cid = item["id"]
    arg = item["command"]
    log_path = out / f"{{cid}}.log"
    t0 = time.monotonic()
    print(f"--- pkg-batch start: {{cid}} ({{arg}}) ---", flush=True)
    with open(log_path, "wb") as lf:
        p = subprocess.run(
            ["packaging/check", "--work", "/var/tmp/pvw", arg],
            cwd="/var/lib/haskoin/repos/haskoin-store",
            env=env, stdout=lf, stderr=subprocess.STDOUT,
        )
    sec = round(time.monotonic() - t0)
    status = "PASS" if p.returncode == 0 else f"FAIL(rc={{p.returncode}})"
    print(f"--- pkg-batch done: {{cid}}: {{status}} ({{sec}}s) ---", flush=True)
    return cid, {{"rc": p.returncode, "seconds": sec}}

with concurrent.futures.ThreadPoolExecutor(max_workers=par) as ex:
    for cid, res in ex.map(run_one, spec):
        results[cid] = res

(out / "results.json").write_text(json.dumps(results, indent=2))
"""
    script = f"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init {shlex.quote(name)}

step_pkg_batch() {{
  rm -rf /var/lib/haskoin /var/tmp/pvw /tmp/batch-out /tmp/batch-emit
  mkdir -p /var/lib/haskoin /var/tmp/pvw /tmp/batch-out /tmp/batch-emit
  tar -xzf /run/job/inputs/workspace.tar.gz -C /var/lib/haskoin
  tar -xzf /run/job/inputs/pkg-work.tar.gz -C /var/tmp/pvw
  cat > /tmp/run-pkg-batch.py <<'HASKOIN_PKGBATCH_EOF'
{runner_py}HASKOIN_PKGBATCH_EOF
  chmod 755 /tmp/run-pkg-batch.py
  python3 /tmp/run-pkg-batch.py
  tar -C /tmp/batch-out -czf /tmp/batch-emit/batch.tar.gz .
  job_emit_outputs /tmp/batch-emit
}}

job_step {shlex.quote(name)} step_pkg_batch
job_finish
"""
    tmp_out = Path(tempfile.mkdtemp(prefix=f"{name}-", dir=out_dir.parent))
    try:
        rc = run_cached_vm(
            base_ref, name, script,
            {"workspace.tar.gz": ws, "pkg-work.tar.gz": work_tar, "batch-spec.json": Path(spec_path)},
            cpus=cpus, memory=memory, disk_size="60G", network="internet", timeout=timeout,
            outputs_dir=tmp_out, top=top, priority=80,
        )
        if rc != 0:
            return rc
        subprocess.run(["tar", "-C", str(out_dir), "-xzf", str(tmp_out / "batch.tar.gz")], check=True)
        return 0
    finally:
        shutil.rmtree(tmp_out, ignore_errors=True)


def run_nix_pkg_vm(pkg, top=ROOT):
    """Build and test a single flake package (e.g. haskoin-indexer, haskoin-wallet) inside toolchain-vm."""
    top = Path(top).resolve()
    base_ref = ensure_toolchain_vm(top)
    ws = workspace_tarball(top)
    extra = {"workspace.tar.gz": ws}
    local_cache = cached_nix_store_cache(top)
    if local_cache is not None:
        extra["local-nix-cache"] = local_cache
    cpus = 10 if pkg == "haskoin-wallet" else 6
    script = f"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init "nix-{pkg}"
JOBS=$(nproc)
[ "$JOBS" -ge 1 ] || JOBS=2

step_check() {{
  mkdir -p /nix/var/nix/builds
  mount -t tmpfs -o size=8G,mode=0755 tmpfs /nix/var/nix/builds || true
  systemctl start nix-daemon.service || true
  rm -rf /var/lib/haskoin
  mkdir -p /var/lib/haskoin
  tar -xzf /run/job/inputs/workspace.tar.gz -C /var/lib/haskoin
  chown -R tester:tester /var/lib/haskoin
  cat > /tmp/run-nix-pkg.sh <<HASKOIN_NIX_EOF
#!/usr/bin/env bash
set -euo pipefail
cd /var/lib/haskoin
extra_opts=()
if [ -f /run/job/inputs/local-nix-cache/pubkey ] && [ -d /run/job/inputs/local-nix-cache/repo ]; then
  extra_opts+=(
    --option extra-substituters "file:///run/job/inputs/local-nix-cache/repo"
    --option extra-trusted-public-keys "\\$(cat /run/job/inputs/local-nix-cache/pubkey)"
  )
fi
nix build --option build-dir /nix/var/nix/builds --max-jobs 2 --cores ${{JOBS}} "\\${{extra_opts[@]}}" --print-build-logs --no-link '.?submodules=1#{pkg}'
HASKOIN_NIX_EOF
  chmod 755 /tmp/run-nix-pkg.sh
  as_tester "bash /tmp/run-nix-pkg.sh"
}}

job_step "nix build .#{pkg}" step_check
job_finish
"""
    min_v = 4
    if pkg == "haskoin-wallet":
        try:
            w = subprocess.run([vm.cells_bin(), "workers"], capture_output=True, text=True, timeout=10)
            if any(line.split()[:2] in (["xps", "UP"], ["white", "UP"]) for line in w.stdout.splitlines()):
                min_v = 8
        except Exception:
            pass
    return run_cached_vm(
        base_ref, f"nix-{pkg}", script, extra,
        cpus=cpus, memory=12 if pkg == "haskoin-wallet" else 10, disk_size="60G", network="internet", timeout=7200,
        top=top, priority=100 if pkg == "haskoin-wallet" else 90, min_vcpus=min_v,
    )


def run_suite_ubuntu_vm(top=ROOT):
    top = Path(top).resolve()
    base_ref = ensure_stack_vm("ubuntu", top)
    ws = workspace_tarball(top)
    cdir = cache_root(top)
    bin_dst = built_bin_path("ubuntu", top)
    script = f"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init "suite-ubuntu"
JOBS=$(nproc)
[ "$JOBS" -ge 1 ] || JOBS=2

step_suite() {{
{RSYNC_WORKSPACE_SH}
  ln -sfn /var/lib/haskoin/repos/tools /var/lib/haskoin/.jprupp-tools
  mkdir -p /tmp/bout
  chown -R tester:tester /var/lib/haskoin /stack-root /tmp/bout
  as_tester "
    set -euo pipefail
    export STACK_ROOT=/stack-root
    export PATH=/var/lib/haskoin/repos/tools:/usr/local/bin:\\$PATH
    export PACKAGES=''
    export BENCH=false
    export WERROR=false
    export DOCS=true
    export LIMIT=0
    export BASE=''
    export EXTRA_ENV=''
    export SCRIPTS=''
    cd /var/lib/haskoin/repos/haskoin-store
    /var/lib/haskoin/repos/tools/ci-local.d/steps/job.sh os
    stack --no-nix --install-ghc --jobs $JOBS build --test --no-run-tests --copy-bins --local-bin-path /tmp/bout haskoin-store:exe:haskoin-store
  "
  job_emit_outputs /tmp/bout
}}

job_step "suite-ubuntu (haskoin-store Stack build, docs, and tests on Ubuntu 26.04)" step_suite
job_finish
"""
    tmp_out = Path(tempfile.mkdtemp(prefix="ubuntu-bin-", dir=cdir))
    try:
        rc = run_cached_vm(
            base_ref, "suite-ubuntu", script, {"workspace.tar.gz": ws},
            cpus=6, memory=8, disk_size="50G", network="internet", timeout=7200,
            outputs_dir=tmp_out, top=top, priority=90,
        )
        if rc == 0:
            built = tmp_out / "haskoin-store"
            if built.is_file():
                bin_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(built, bin_dst)
                bin_dst.chmod(0o755)
        return rc
    finally:
        shutil.rmtree(tmp_out, ignore_errors=True)


def ensure_pod_artifacts(top=ROOT, cache_dir=None):
    """Build image.tar, quadlet-tarballs, and CoreOS butane ignition inside toolchain-vm."""
    top = Path(top).resolve()
    cdir = Path(cache_dir) if cache_dir else cache_root(top)
    store = top / "repos" / "haskoin-store"
    key = hashlib.sha256(
        (_git(store, "rev-parse", "HEAD^{tree}") + (top / "flake.lock").read_text()).encode()
    ).hexdigest()[:16]
    dest = cdir / "pod-artifacts" / key
    marker = dest / "READY"
    with vm.file_lock(cdir / "pod-artifacts" / f"{key}.lock"):
        if marker.exists():
            return dest
        base_ref = ensure_toolchain_vm(top)
        ws = workspace_tarball(top)
        script = r"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init "pod-artifacts"
JOBS=$(nproc)
[ "$JOBS" -ge 1 ] || JOBS=2

step_build() {
  rm -rf /var/lib/haskoin /tmp/art
  mkdir -p /var/lib/haskoin /tmp/art/out
  tar -xzf /run/job/inputs/workspace.tar.gz -C /var/lib/haskoin
  cd /var/lib/haskoin
  nix build --max-jobs 2 --cores "$JOBS" '.?submodules=1#image' --out-link /tmp/art/image
  nix build --max-jobs 2 --cores "$JOBS" '.?submodules=1#quadlet-tarballs' --out-link /tmp/art/quadlet-tarballs
  /tmp/art/image > /tmp/art/out/image.tar
  cp /tmp/art/quadlet-tarballs/haskoin-store-quadlet-*.tar.gz /tmp/art/out/
  # Pre-compile CoreOS example butane -> ignition JSON so host needs no butane
  /usr/local/bin/butane --strict < /var/lib/haskoin/repos/haskoin-store/coreos/haskoin-btcreg.bu \
    > /tmp/art/out/example.ign
  mkdir -p /tmp/art/emit
  tar -C /tmp/art/out -cf /tmp/art/emit/artifacts.tar .
  job_emit_outputs /tmp/art/emit
}

job_step "build OCI image, quadlet tarballs, and CoreOS butane ignition" step_build
job_finish
"""
        tmp_out = Path(tempfile.mkdtemp(prefix="pod-art-", dir=cdir / "pod-artifacts"))
        try:
            rc = run_cached_vm(
                base_ref, "pod-artifacts", script, {"workspace.tar.gz": ws},
                cpus=4, memory=8, disk_size="60G", network="internet", timeout=3600,
                outputs_dir=tmp_out, top=top,
            )
            if rc != 0:
                raise RuntimeError(f"pod-artifacts VM failed (rc={rc})")
            dest.mkdir(parents=True, exist_ok=True)
            subprocess.run(["tar", "-C", str(dest), "-xf", str(tmp_out / "artifacts.tar")], check=True)
            marker.write_text(key + "\n")
            return dest
        finally:
            shutil.rmtree(tmp_out, ignore_errors=True)


def compile_butane_vm(bu_text, files_dir=None, top=ROOT):
    """Compile a Butane YAML config into Ignition JSON inside toolchain-vm (zero local Nix/butane)."""
    top = Path(top).resolve()
    base_ref = ensure_toolchain_vm(top)
    with tempfile.TemporaryDirectory(prefix="butane-vm-") as td:
        td_p = Path(td)
        extra = {}
        bu_file = td_p / "input.bu"
        bu_file.write_bytes(bu_text if isinstance(bu_text, bytes) else bu_text.encode())
        extra["input.bu"] = bu_file
        if files_dir:
            extra["files"] = Path(files_dir)
        flag = "--files-dir /run/job/inputs/files" if files_dir else ""
        script = f"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init "butane-compile"
step_run() {{
  mkdir -p /tmp/bout
  /usr/local/bin/butane --strict {flag} < /run/job/inputs/input.bu > /tmp/bout/out.ign
  job_emit_outputs /tmp/bout
}}
job_step "compile butane to ignition" step_run
job_finish
"""
        out_dir = td_p / "out"
        rc = run_cached_vm(
            base_ref, "butane-compile", script, extra,
            cpus=2, memory=2, disk_size="60G", network="none", timeout=600,
            outputs_dir=out_dir, top=top,
        )
        if rc != 0:
            raise RuntimeError(f"butane-compile VM failed (rc={rc})")
        return (out_dir / "out.ign").read_bytes()


def ensure_pkg_vm_sites(top=ROOT, cache_dir=None):
    """Build the 3-revision deb/rpm packages and throwaway signed repos inside toolchain-vm."""
    top = Path(top).resolve()
    cdir = Path(cache_dir) if cache_dir else cache_root(top)
    store = top / "repos" / "haskoin-store"
    sha = _git(store, "rev-parse", "HEAD")
    key = hashlib.sha256((sha + (top / "flake.lock").read_text()).encode()).hexdigest()[:16]
    dest = cdir / "pkg-vm" / key
    meta = dest / "meta.json"
    with vm.file_lock(cdir / "pkg-vm" / f"{key}.lock"):
        if meta.exists():
            return dest
        base_ref = ensure_toolchain_vm(top)
        ws = workspace_tarball(top)
        extra = {"workspace.tar.gz": ws}
        pkey = hashlib.sha256(
            (_git(store, "rev-parse", "HEAD^{tree}") + (top / "flake.lock").read_text()).encode()
        ).hexdigest()[:16]
        pod_img = cdir / "pod-artifacts" / pkey / "image.tar"
        if pod_img.is_file():
            extra["image.tar"] = pod_img
        script = r"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init "pkg-vm-sites"

step_build_sites() {
  rm -rf /var/lib/haskoin /var/tmp/pvc /var/tmp/pve
  mkdir -p /var/lib/haskoin /var/tmp/pvc /var/tmp/pve
  tar -xzf /run/job/inputs/workspace.tar.gz -C /var/lib/haskoin
  export HASKOIN_VM_BACKEND=local
  export HASKOIN_CONTAINER_BACKEND=local
  if [ -f /run/job/inputs/image.tar ]; then
    export HASKOIN_IMAGE_TAR=/run/job/inputs/image.tar
  fi
  python3 - <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, "/var/lib/haskoin/repos/haskoin-store/scripts/release-tests.d")
import package_vm
cache_dir, _meta = package_vm.build_package_sites(
    Path("/var/lib/haskoin/repos/haskoin-store"),
    Path("/var/tmp/pvc"),
)
Path("/var/tmp/pvc/RESULT_DIR").write_text(str(cache_dir))
PY
  result_dir=$(cat /var/tmp/pvc/RESULT_DIR)
  tar -C "$result_dir" -czf /var/tmp/pve/sites.tar.gz .
  job_emit_outputs /var/tmp/pve
}

job_step "build 3-revision deb/rpm packages and static repos" step_build_sites
job_finish
"""
        tmp_out = Path(tempfile.mkdtemp(prefix="pkgvm-", dir=cdir / "pkg-vm"))
        try:
            rc = run_cached_vm(
                base_ref, "pkg-vm-sites", script, extra,
                cpus=4, memory=8, disk_size="60G", network="internet", timeout=3600,
                outputs_dir=tmp_out, top=top, priority=100,
            )
            if rc != 0:
                raise RuntimeError(f"pkg-vm-sites VM failed (rc={rc})")
            dest.mkdir(parents=True, exist_ok=True)
            subprocess.run(["tar", "-C", str(dest), "-xzf", str(tmp_out / "sites.tar.gz")], check=True)
            return dest
        finally:
            shutil.rmtree(tmp_out, ignore_errors=True)


def build_nixos_image_vm(name, out_dir, top=ROOT):
    """Build .#<name>-image (nixos.qcow2) inside toolchain-vm and extract it into out_dir."""
    top = Path(top).resolve()
    base_ref = ensure_toolchain_vm(top)
    ws = workspace_tarball(top)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    extra = {"workspace.tar.gz": ws}
    local_cache = cached_nix_store_cache(top)
    if local_cache is not None:
        extra["local-nix-cache"] = local_cache
    script = f"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init "build-{name}-image"
JOBS=$(nproc)
[ "$JOBS" -ge 1 ] || JOBS=2

step_build() {{
  mkdir -p /nix/var/nix/builds
  mount -t tmpfs -o size=6G,mode=0755 tmpfs /nix/var/nix/builds || true
  rm -rf /var/lib/haskoin /tmp/nixos-out
  mkdir -p /var/lib/haskoin /tmp/nixos-out
  tar -xzf /run/job/inputs/workspace.tar.gz -C /var/lib/haskoin
  cd /var/lib/haskoin
  extra_opts=()
  if [ -f /run/job/inputs/local-nix-cache/pubkey ] && [ -d /run/job/inputs/local-nix-cache/repo ]; then
    extra_opts+=(
      --option extra-substituters "file:///run/job/inputs/local-nix-cache/repo"
      --option extra-trusted-public-keys "$(cat /run/job/inputs/local-nix-cache/pubkey)"
    )
  fi
  out=$(nix build --option build-dir /nix/var/nix/builds --max-jobs 2 --cores "$JOBS" "${{extra_opts[@]}}" --no-link --print-out-paths '.?submodules=1#{name}-image' | tail -n 1)
  cp "$out/nixos.qcow2" /tmp/nixos-out/nixos.qcow2
  chmod 644 /tmp/nixos-out/nixos.qcow2
  job_emit_outputs /tmp/nixos-out
}}

job_step "nix build {name}-image" step_build
job_finish
"""
    rc = run_cached_vm(
        base_ref, f"build-{name}-image", script, extra,
        cpus=8, memory=10, disk_size="60G", network="internet", timeout=7200,
        outputs_dir=out_dir, top=top, priority=100, min_vcpus=4,
    )
    if rc != 0:
        raise RuntimeError(f"build-{name}-image VM failed (rc={rc})")
    return out_dir / "nixos.qcow2"


def build_native_store_vm(distro_name, out_dir, cpus=4, memory=8, top=ROOT):
    """Build haskoin-store binary inside stack-vm-<distro> and extract it to out_dir/haskoin-store."""
    top = Path(top).resolve()
    base_ref = ensure_stack_vm(distro_name, top)
    ws = workspace_tarball(top)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    script = f"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init "native-store-build"
JOBS=$(nproc)
[ "$JOBS" -ge 1 ] || JOBS=2

step_build() {{
{RSYNC_WORKSPACE_SH}
  mkdir -p /tmp/bout
  chown -R tester:tester /var/lib/haskoin /tmp/bout /stack-root
  as_tester "
    set -euo pipefail
    export STACK_ROOT=/stack-root
    cd /var/lib/haskoin/repos/haskoin-store
    stack --no-nix --jobs $JOBS build --copy-bins --local-bin-path /tmp/bout haskoin-store:exe:haskoin-store
    ldd /tmp/bout/haskoin-store
  "
  job_emit_outputs /tmp/bout
}}

job_step "stack build haskoin-store:exe:haskoin-store" step_build
job_finish
"""
    rc = run_cached_vm(
        base_ref, f"native-build-{distro_name}", script, {"workspace.tar.gz": ws},
        cpus=cpus, memory=memory, disk_size="50G", network="internet", timeout=7200,
        outputs_dir=out_dir, top=top, priority=85,
    )
    if rc != 0:
        raise RuntimeError(f"native-build-{distro_name} VM failed (rc={rc})")
    binary = out_dir / "haskoin-store"
    binary.chmod(0o755)
    return binary


def run_pkg_check_vm(subcmd, target=None, top=ROOT):
    """Run packaging/check <subcmd> [target] inside toolchain-vm (100% VM, zero host Podman)."""
    top = Path(top).resolve()
    cdir = cache_root(top)
    store = top / "repos" / "haskoin-store"
    sha = _git(store, "rev-parse", "HEAD")
    pkg_work_cache = cdir / "packaging-check" / sha
    pkg_work_cache.mkdir(parents=True, exist_ok=True)
    base_ref = ensure_toolchain_vm(top)
    ws = workspace_tarball(top)
    arg_str = f"{subcmd} {target}" if target else subcmd
    name = f"{subcmd}-{target}" if target else subcmd

    extra = {"workspace.tar.gz": ws}
    work_tar = pkg_work_cache / "pkg-work.tar.gz"
    if subcmd != "packages-build":
        if not work_tar.exists():
            raise RuntimeError(f"missing {work_tar}: run packages-build first")
        extra["pkg-work.tar.gz"] = work_tar

    network = "none" if subcmd == "packages-hooks" else "internet"
    emit_work = subcmd in ("packages-build", "packages-repo")
    out_dir = Path(tempfile.mkdtemp(prefix=f"{name}-", dir=pkg_work_cache)) if emit_work else None

    unpack_work = (
        'mkdir -p /var/tmp/pvw && tar -xzf /run/job/inputs/pkg-work.tar.gz -C /var/tmp/pvw'
        if subcmd != "packages-build"
        else 'mkdir -p /var/tmp/pvw'
    )
    pack_work = (
        'mkdir -p /var/tmp/pwe && tar -C /var/tmp/pvw -czf /var/tmp/pwe/pkg-work.tar.gz . && job_emit_outputs /var/tmp/pwe'
        if emit_work
        else ''
    )

    script = f"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init {shlex.quote(name)}

step_run() {{
  rm -rf /var/lib/haskoin /var/tmp/pvw /var/tmp/pwe
  mkdir -p /var/lib/haskoin
  tar -xzf /run/job/inputs/workspace.tar.gz -C /var/lib/haskoin
  {unpack_work}
  export HASKOIN_CONTAINER_BACKEND=local
  cd /var/lib/haskoin/repos/haskoin-store
  packaging/check --work /var/tmp/pvw {shlex.quote(arg_str)}
  {pack_work}
}}

job_step {shlex.quote('packaging/check ' + arg_str)} step_run
job_finish
"""
    try:
        rc = run_cached_vm(
            base_ref, name, script, extra,
            cpus=4 if subcmd == "packages-build" else 2,
            memory=4,
            disk_size="60G", network=network, timeout=3600,
            outputs_dir=out_dir, top=top, priority=90,
        )
        if rc == 0 and emit_work and out_dir is not None:
            produced = out_dir / "pkg-work.tar.gz"
            if produced.exists():
                tmp_dst = work_tar.with_suffix(".tmp.tar.gz")
                shutil.copy2(produced, tmp_dst)
                tmp_dst.rename(work_tar)
        return rc
    finally:
        if out_dir is not None:
            shutil.rmtree(out_dir, ignore_errors=True)


def run_check_nix_cache_vm(top=ROOT):
    top = Path(top).resolve()
    base_ref = ensure_toolchain_vm(top)
    ws = workspace_tarball(top)
    script = r"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init "check-nix-cache"
step_check() {
  rm -rf /var/lib/haskoin
  mkdir -p /var/lib/haskoin
  tar -xzf /run/job/inputs/workspace.tar.gz -C /var/lib/haskoin
  cd /var/lib/haskoin
  scripts/publish-nix-cache --local --check
}
job_step "publish-nix-cache --local --check" step_check
job_finish
"""
    return run_cached_vm(
        base_ref, "check-nix-cache", script, {"workspace.tar.gz": ws},
        cpus=2, memory=4, disk_size="60G", network="internet", timeout=1800, top=top,
    )


def run_sdist_vm(pkgs, out_dir, top=ROOT):
    """Build Hackage source tarballs (sdist) for PKGS inside toolchain-vm into out_dir."""
    top = Path(top).resolve()
    base_ref = ensure_toolchain_vm(top)
    ws = workspace_tarball(top)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    pkg_list = " ".join(shlex.quote(p) for p in pkgs)
    script = f"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init "hackage-sdist"
step_sdist() {{
  rm -rf /var/lib/haskoin /tmp/sdist-out
  mkdir -p /var/lib/haskoin /tmp/sdist-out
  tar -xzf /run/job/inputs/workspace.tar.gz -C /var/lib/haskoin
  chown -R tester:tester /var/lib/haskoin /tmp/sdist-out
  as_tester "
    set -euo pipefail
    export STACK_ROOT=/stack-root
    cd /var/lib/haskoin
    for p in {pkg_list}; do
      (cd repos/\\$p && stack sdist --tar-dir /tmp/sdist-out .)
    done
  "
  job_emit_outputs /tmp/sdist-out
}}
job_step "stack sdist {pkg_list}" step_sdist
job_finish
"""
    return run_cached_vm(
        base_ref, "hackage-sdist", script, {"workspace.tar.gz": ws},
        cpus=2, memory=4, disk_size="60G", network="none", timeout=1800,
        outputs_dir=out_dir, top=top,
    )


def run_hackage_artifacts_vm(pkgs, out_dir, name=None, cpus=4, memory=8, parallel=2, top=ROOT):
    """Build Hackage sdist and docs tarballs for PKGS inside toolchain-vm using Nix devShells."""
    top = Path(top).resolve()
    base_ref = ensure_toolchain_vm(top)
    ws = workspace_tarball(top)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    job_name = name or f"release-artifacts-{pkgs[0]}"
    pkg_json = json.dumps(list(pkgs))
    runner_py = f"""#!/usr/bin/env python3
import concurrent.futures, glob, json, os, re, shutil, subprocess, sys, time
from pathlib import Path

pkgs = {pkg_json}
out = Path("/tmp/rel-out")
out.mkdir(parents=True, exist_ok=True)
par = max(1, min({int(parallel)}, len(pkgs)))

def pkg_version(pkg):
    text = (Path("/var/lib/haskoin/repos") / pkg / "package.yaml").read_text()
    m = re.search(r"^version:\\s*(\\S+)", text, re.M)
    if not m:
        raise RuntimeError(f"no version in repos/{{pkg}}/package.yaml")
    return m.group(1)

def build_one(pkg):
    ver = pkg_version(pkg)
    t0 = time.monotonic()
    print(f"--- release-artifacts start: {{pkg}} {{ver}} ---", flush=True)
    bdir = f"/tmp/haddock-{{pkg}}"
    cmd = (
        f"set -euo pipefail; "
        f"cd /var/lib/haskoin/repos/{{pkg}}; "
        f"cabal check > /tmp/cabal-check-{{pkg}}.log 2>&1 || true; "
        f"if grep -q 'Hackage would reject this package' /tmp/cabal-check-{{pkg}}.log; then "
        f"  cat /tmp/cabal-check-{{pkg}}.log >&2; exit 1; "
        f"fi; "
        f"cabal sdist --output-directory /tmp/rel-out .; "
        f"cabal haddock --builddir={{bdir}} --haddock-for-hackage lib:{{pkg}}"
    )
    p = subprocess.run(
        ["nix", "develop", "--option", "build-dir", "/nix/var/nix/builds", "--no-write-lock-file",
         f"path:.#{{pkg}}", "--command", "bash", "-c", cmd],
        cwd="/var/lib/haskoin",
    )
    if p.returncode != 0:
        raise RuntimeError(f"release-artifacts failed for {{pkg}} (rc={{p.returncode}})")
    sdist = out / f"{{pkg}}-{{ver}}.tar.gz"
    if not sdist.is_file():
        raise RuntimeError(f"missing sdist {{sdist}}")
    docs_matches = glob.glob(f"{{bdir}}/{{pkg}}-{{ver}}-docs.tar.gz")
    if not docs_matches:
        raise RuntimeError(f"missing docs archive in {{bdir}} for {{pkg}}-{{ver}}")
    shutil.copy2(docs_matches[0], out / f"{{pkg}}-{{ver}}-docs.tar.gz")
    sec = round(time.monotonic() - t0)
    print(f"--- release-artifacts done: {{pkg}} {{ver}} ({{sec}}s) ---", flush=True)

with concurrent.futures.ThreadPoolExecutor(max_workers=par) as ex:
    futs = [ex.submit(build_one, p) for p in pkgs]
    for f in futs:
        f.result()
"""
    script = f"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init {shlex.quote(job_name)}

step_artifacts() {{
  rm -rf /var/lib/haskoin /tmp/rel-out /tmp/rel-emit
  mkdir -p /var/lib/haskoin /tmp/rel-out /tmp/rel-emit /nix/var/nix/builds
  mountpoint -q /nix/var/nix/builds || mount -t tmpfs -o size=6G,mode=0755 tmpfs /nix/var/nix/builds
  tar -xzf /run/job/inputs/workspace.tar.gz -C /var/lib/haskoin
  chown -R tester:tester /var/lib/haskoin /tmp/rel-out
  cat > /tmp/build-release-artifacts.py <<'HASKOIN_RELART_EOF'
{runner_py}HASKOIN_RELART_EOF
  chmod 755 /tmp/build-release-artifacts.py
  as_tester "python3 /tmp/build-release-artifacts.py"
  tar -C /tmp/rel-out -czf /tmp/rel-emit/artifacts.tar.gz .
  job_emit_outputs /tmp/rel-emit
}}

job_step {shlex.quote(job_name)} step_artifacts
job_finish
"""
    tmp_out = Path(tempfile.mkdtemp(prefix=f"{job_name}-", dir=out_dir.parent))
    try:
        rc = run_cached_vm(
            base_ref, job_name, script, {"workspace.tar.gz": ws},
            cpus=cpus, memory=memory, disk_size="60G", network="internet", timeout=3600,
            outputs_dir=tmp_out, top=top, priority=95,
        )
        if rc != 0:
            return rc
        subprocess.run(["tar", "-C", str(out_dir), "-xzf", str(tmp_out / "artifacts.tar.gz")], check=True)
        return 0
    finally:
        shutil.rmtree(tmp_out, ignore_errors=True)


def run_release_packages_vm(commit, version, out_dir, cpus=4, memory=8, top=ROOT):
    """Build and fast-check haskoin-store .deb/.rpm release packages inside toolchain-vm."""
    top = Path(top).resolve()
    base_ref = ensure_toolchain_vm(top)
    ws = workspace_tarball(top)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    script = f"""#!/usr/bin/env bash
source /run/job/inputs/lib.sh
job_init "release-packages"

step_packages() {{
  rm -rf /var/lib/haskoin /var/tmp/rel-pkg /var/tmp/rel-pkg-chk /tmp/pkg-emit
  mkdir -p /var/lib/haskoin /tmp/pkg-emit /nix/var/nix/builds
  mountpoint -q /nix/var/nix/builds || mount -t tmpfs -o size=6G,mode=0755 tmpfs /nix/var/nix/builds
  tar -xzf /run/job/inputs/workspace.tar.gz -C /var/lib/haskoin
  export HASKOIN_CONTAINER_BACKEND=local
  cd /var/lib/haskoin/repos/haskoin-store
  packaging/build --commit {shlex.quote(commit)} --release {shlex.quote(version)} --out /var/tmp/rel-pkg
  packaging/check --commit {shlex.quote(commit)} --work /var/tmp/rel-pkg-chk \\
    packages-build packages-repo packages-publish packages-hooks
  printf 'commit=%s\\n' {shlex.quote(commit)} > /var/tmp/rel-pkg/.cells-checked
  tar -C /var/tmp/rel-pkg -czf /tmp/pkg-emit/packages.tar.gz .
  job_emit_outputs /tmp/pkg-emit
}}

job_step "release-packages {version}" step_packages
job_finish
"""
    tmp_out = Path(tempfile.mkdtemp(prefix="release-packages-", dir=out_dir.parent))
    try:
        rc = run_cached_vm(
            base_ref, "release-packages", script, {"workspace.tar.gz": ws},
            cpus=cpus, memory=memory, disk_size="60G", network="internet", timeout=3600,
            outputs_dir=tmp_out, top=top, priority=95,
        )
        if rc != 0:
            return rc
        subprocess.run(["tar", "-C", str(out_dir), "-xzf", str(tmp_out / "packages.tar.gz")], check=True)
        return 0
    finally:
        shutil.rmtree(tmp_out, ignore_errors=True)


def main(argv=None):
    p = argparse.ArgumentParser(description="Run Haskoin checks and release builds inside cells VMs.")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("warm-base", help="Build/ensure toolchain-vm and all 3 stack-vm-{fedora,ubuntu,debian} images.")
    sb = sub.add_parser("stack-build", help="Run stack-build in a VM and publish built-stack-<state_id>.")
    sb.add_argument("--force", action="store_true")
    db = sub.add_parser("dev-build", help="Run haskell-dev build across all packages and publish built-dev-<state_id>.")
    db.add_argument("--force", action="store_true")

    rb = sub.add_parser("run-built", help="Run a command inside built-stack, built-dev, or toolchain VM.")
    rb.add_argument("--layer", choices=("stack", "dev", "toolchain"), required=True)
    rb.add_argument("--folder", default=".")
    rb.add_argument("--name", required=True)
    rb.add_argument("--vcpus", type=int, default=4)
    rb.add_argument("--memory", type=int, default=6)
    rb.add_argument("--network", choices=("none", "internet"), default="none")
    rb.add_argument("--valkey", action="store_true")
    rb.add_argument("--timeout", type=int, default=5400)
    rb.add_argument("command")

    ba = sub.add_parser("run-batch", help="Run multiple fast checks inside one built-stack, built-dev, or toolchain VM.")
    ba.add_argument("--layer", choices=("stack", "dev", "pkg", "toolchain"), required=True)
    ba.add_argument("--spec", required=True)
    ba.add_argument("--out", required=True)
    ba.add_argument("--name", required=True)
    ba.add_argument("--vcpus", type=int, default=4)
    ba.add_argument("--memory", type=int, default=6)
    ba.add_argument("--network", choices=("none", "internet"), default="none")
    ba.add_argument("--parallel", type=int, default=1)
    ba.add_argument("--valkey", action="store_true")
    ba.add_argument("--timeout", type=int, default=3600)

    sub.add_parser("nix-checks", help="Run nix flake check inside toolchain-vm.")
    np = sub.add_parser("nix-pkg", help="Build and test one flake package inside toolchain-vm.")
    np.add_argument("pkg")
    sub.add_parser("suite-ubuntu", help="Run suite-ubuntu inside stack-vm-ubuntu.")

    pk = sub.add_parser("pkg-check", help="Run packaging/check inside toolchain-vm.")
    pk.add_argument("subcmd")
    pk.add_argument("target", nargs="?")

    sub.add_parser("check-nix-cache", help="Run scripts/publish-nix-cache --local --check inside toolchain-vm.")

    sd = sub.add_parser("sdist", help="Build Hackage sdist tarballs inside toolchain-vm.")
    sd.add_argument("--out", required=True)
    sd.add_argument("pkgs", nargs="+")

    ra = sub.add_parser("release-artifacts", help="Build Hackage sdist + docs tarballs inside toolchain-vm.")
    ra.add_argument("--out", required=True)
    ra.add_argument("--name", default=None)
    ra.add_argument("--vcpus", type=int, default=4)
    ra.add_argument("--memory", type=int, default=8)
    ra.add_argument("--parallel", type=int, default=2)
    ra.add_argument("pkgs", nargs="+")

    rp = sub.add_parser("release-packages", help="Build and check haskoin-store .deb/.rpm release packages inside toolchain-vm.")
    rp.add_argument("--commit", required=True)
    rp.add_argument("--version", required=True)
    rp.add_argument("--out", required=True)
    rp.add_argument("--vcpus", type=int, default=4)
    rp.add_argument("--memory", type=int, default=8)

    args = p.parse_args(argv)
    vm.install_cells_signal_handlers()
    if args.cmd == "warm-base":
        ws = workspace_tarball(ROOT)
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            futs = [
                ex.submit(ensure_toolchain_vm, ROOT, ws),
                *[ex.submit(ensure_stack_vm, d, ROOT, ws) for d in ("ubuntu", "debian")],
                *[ex.submit(ensure_test_vm, d, ROOT) for d in ("fedora", "ubuntu", "debian")],
            ]
            for f in concurrent.futures.as_completed(futs):
                vm.log(f"ready: {f.result()}")
        return 0
    if args.cmd == "stack-build":
        ensure_built_stack_vm(ROOT, force=args.force)
        return 0
    if args.cmd == "dev-build":
        ensure_built_dev_vm(ROOT, force=args.force)
        return 0
    if args.cmd == "run-built":
        return run_built_command(
            args.layer, args.folder, args.command, args.name,
            cpus=args.vcpus, memory=args.memory, network=args.network,
            with_valkey=args.valkey, timeout=args.timeout, top=ROOT,
        )
    if args.cmd == "run-batch":
        if args.layer == "pkg":
            return run_pkg_batch_vm(
                args.spec, args.out, args.name,
                cpus=args.vcpus, memory=args.memory, parallel=args.parallel,
                timeout=args.timeout, top=ROOT,
            )
        return run_batch_vm(
            args.layer, args.spec, args.out, args.name,
            cpus=args.vcpus, memory=args.memory, network=args.network,
            parallel=args.parallel, with_valkey=args.valkey,
            timeout=args.timeout, top=ROOT,
        )
    if args.cmd == "nix-checks":
        return run_nix_checks_vm(ROOT)
    if args.cmd == "nix-pkg":
        return run_nix_pkg_vm(args.pkg, ROOT)
    if args.cmd == "suite-ubuntu":
        return run_suite_ubuntu_vm(ROOT)
    if args.cmd == "pkg-check":
        return run_pkg_check_vm(args.subcmd, args.target, top=ROOT)
    if args.cmd == "check-nix-cache":
        return run_check_nix_cache_vm(ROOT)
    if args.cmd == "sdist":
        return run_sdist_vm(args.pkgs, args.out, top=ROOT)
    if args.cmd == "release-artifacts":
        return run_hackage_artifacts_vm(
            args.pkgs, args.out, name=args.name,
            cpus=args.vcpus, memory=args.memory, parallel=args.parallel, top=ROOT,
        )
    if args.cmd == "release-packages":
        return run_release_packages_vm(
            args.commit, args.version, args.out,
            cpus=args.vcpus, memory=args.memory, top=ROOT,
        )
    return 2


if __name__ == "__main__":
    sys.exit(main())
