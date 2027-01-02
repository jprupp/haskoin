#!/usr/bin/env python3
"""Run the checks that a merge or a release of Haskoin needs, side by side, and keep their results.

    scripts/run_checks.py list merge             the checks of a merge: id, memory, cores, command
    scripts/run_checks.py run merge              run those that have not passed yet, in cells VMs
    scripts/run_checks.py run release            the same for a release: all 74 checks in cells VMs
    scripts/run_checks.py run release --local    run locally on this host instead of cells VMs
    scripts/run_checks.py run release ID...      only these, and what they need, even if they passed before
    scripts/run_checks.py report release         the results so far, also while they run
    scripts/run_checks.py note ID TEXT           a remark that the report shows with a check
    scripts/run_checks.py hold --memory GB --cores N [--kind K] -- CMD...
                                                 run CMD under the same host-wide budget and cgroup slice

By default, `run` dispatches every check as an isolated VM through `bin/cells` using cached qcow2 layers
(scripts/cells_vm.py), requiring only git, python3, genisoimage, and bin/cells on the submitting host (no local
Nix, GHCup, Stack, Cabal, or Podman). Passing `--local` uses the host-wide budget shared across workspaces via
flock slots under ~/.cache/haskoin-work/slots/ and background-haskoin.slice (systemd --user).
report takes --format text, markdown, html (one file that stands alone) or json, and --out FILE.

A result belongs to the files tested: any change in a package or here, outside of the documents at the top and of
the skills, starts from nothing, and a squashed commit with the same files keeps the results. They are in the Git
folder, under run-checks, with the log of each try. A check passes only by its exit code, and only if no committed
file changed while it ran. run exits with 0 only if every check asked for has passed.

It needs what the checks need: Stack, Nix with flakes and jprupp/tools (repos/tools) on the PATH; for a release also
what docs/testing.md of haskoin-store lists. Python 3.11, nothing else.
"""

import argparse
import concurrent.futures
import fcntl
import hashlib
import html
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, replace
from pathlib import Path

# They follow other repositories and hold back no change (merge-feature skill).
APART = {"haskoin-indexer", "haskoin-wallet"}
BUILD_FOLDER = re.compile(r"^\?\? (.*/)?(\.stack-work[^/]*|dist-[^/]*|__pycache__)/$")
SLICE = "background-haskoin.slice"
HOST_RESERVE_GB = 4
RECENT_SECONDS = 120
MAX_VMS = 2
MAX_NIX = 1


class Problem(Exception):
    """Something the person who runs this must put right."""


def git(repo, *args, env=None, stdin=None):
    """The output of a Git command."""
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, input=stdin,
                       env={**os.environ, **(env or {})})
    if r.returncode:
        raise Problem(f"git {' '.join(args)} failed in {repo}:\n{r.stderr.strip()}")
    return r.stdout.rstrip("\n")


def git_or_none(repo, *args):
    """The output of a Git command, or None if it fails, where failure is an answer."""
    try:
        return git(repo, *args)
    except Problem:
        return None


# ---- the state of the files ----


def workspace(start="."):
    """The top of the checkout of jprupp/haskoin that holds this folder, also from inside a package."""
    top = git(start, "rev-parse", "--show-toplevel")
    top = Path(git(start, "rev-parse", "--show-superproject-working-tree") or top)
    if not (top / "stack.yaml").exists() or not (top / "repos").is_dir():
        raise Problem(f"{top} is not a checkout of jprupp/haskoin")
    return top


def gitlinks(top, ref):
    """The commit of each package that a commit of the workspace names."""
    links = {}
    for line in git(top, "ls-tree", ref, "repos/").splitlines():
        meta, path = line.split("\t")
        if meta.startswith("160000"):
            links[path.removeprefix("repos/")] = meta.split()[2]
    return links


def tree(repo, ref):
    return git(repo, "rev-parse", "--verify", ref + "^{tree}")


def state(top, ref="HEAD"):
    """A name for the files of a commit and of the packages it names. Documents at the top and skills do not count."""
    lines = []
    for line in git(top, "ls-tree", "-r", ref).splitlines():
        meta, path = line.split("\t")
        if meta.startswith("160000"):
            name = path.removeprefix("repos/")
            lines.append(f"{path} {tree(top / path, meta.split()[2])}" if name not in APART else path)
        elif not re.fullmatch(r"[^/]+\.md|\.agents/.*|\.claude/.*|\.grok/.*", path):
            lines.append(line)
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16]


def uncommitted(top, untracked=True):
    """What makes the files in the checkout differ from the commit, one line each. Build folders do not count."""
    found = []
    links = gitlinks(top, "HEAD")
    for name, repo in [("haskoin", top)] + [(n, top / "repos" / n) for n in links if n not in APART]:
        if name != "haskoin":
            if not (repo / ".git").exists():
                found.append(f"{name}: not here; git submodule update --init repos/{name}")
                continue
            if git(repo, "rev-parse", "HEAD") != links[name]:
                found.append(f"{name}: not at the commit that this one names")
        status = git(repo, "status", "--porcelain", "--ignore-submodules=all",
                     "--untracked-files=" + ("normal" if untracked else "no"))
        found += [f"{name}: not committed: {x}" for x in status.splitlines() if not BUILD_FOLDER.match(x)]
    return found


# ---- the checks ----


@dataclass
class Check:
    id: str
    group: str
    proves: str
    memory: int  # GB
    cores: int
    folder: str
    command: str
    after: tuple = ()  # starts when these have ended, however they ended
    needs: tuple = ()  # starts only if these have passed
    locks: tuple = ()  # never beside another check with the same lock
    alone: bool = False  # after everything else, with nothing beside it
    measure: bool = False  # a person judges its figures
    kind: str = "other"  # "other", "vm" or "nix" (for host-wide category caps)
    cap: str = "stack"  # capability tag: vm, pkg, nix, stack, scripts
    env: tuple = ()  # extra ("KEY=VALUE", ...) for the check process
    batch: str = ""  # optional batch VM group name (used when use_cells=True)
    batch_cmd: str = ""  # inner command inside the batch VM
    batch_folder: str = ""  # workspace-relative folder inside the batch VM
    batch_layer: str = ""  # "dev", "stack", or "pkg"
    batch_network: str = "none"  # "none" or "internet"
    batch_parallel: int = 1  # concurrent items inside the batch VM
    batch_valkey: bool = False  # start valkey-server inside the batch VM
    batch_vcpus: int = 4  # vCPUs for the batch VM
    batch_memory: int = 6  # RAM (GiB) for the batch VM
    members: tuple = ()  # synthetic batch Check holds its original member Checks


def packages(top):
    """The packages of stack.yaml, those that a merge and a release must keep right."""
    found = re.findall(r"^\s*- repos/(\S+)", (top / "stack.yaml").read_text(), re.M)
    if not found:
        raise Problem("stack.yaml names no package under repos/")
    return found


def touched(top):
    """The packages whose files differ from those that origin/master names."""
    old, new = gitlinks(top, "origin/master"), gitlinks(top, "HEAD")

    def same(name):
        repo = top / "repos" / name
        return name in old and (old[name] == new[name] or git_or_none(repo, "rev-parse", old[name] + "^{tree}")
                                == tree(repo, new[name]))
    return [n for n in new if n not in APART and not same(n)]


def suite_spec(p):
    """Per-package test concurrency, memory and locks so parallel suites cannot thrash the host."""
    if p == "haskoin-store":
        # haskoin-store's spec bakes -N4 -M4g into RTS; 3 workers = 12 threads max (avoid GHCRTS which breaks hpack).
        return 3, 6, 6, ("store-suite",), ()
    if p in ("warpy", "warpy-server"):
        return 2, 3, 2, (), ()
    return 4, 3, 4, (), ()


def test_check(p):
    jobs, mem, cores, extra_locks, env = suite_spec(p)
    return Check("test-" + p, "Test suites", "Every test of the package passes on the development build.", mem, cores,
                 "repos/" + p, f"haskell-dev test --jobs {jobs}", locks=("folder-" + p, *extra_locks), cap="nix",
                 env=env)


def docs_check(p):
    return Check("docs-" + p, "Documentation", "The Haddock pages build with no broken markup and no comment problem.",
                 3, 3, "repos/" + p, "haskell-dev docs", after=("test-" + p,), locks=("folder-" + p,), cap="nix")


def merge_checks(top):
    """What every merge needs: all compiles together, every suite passes, the changed packages are documented."""
    ps, changed = packages(top), touched(top)
    return [
        Check("stack-build", "The whole project", "All packages, tests and benchmarks build from the one stack.yaml.",
              8, 6, ".", "stack --jobs 6 build --test --no-run-tests --bench --no-run-benchmarks", locks=("stack",),
              cap="stack"),
        Check("test-scripts", "Test suites", "The scripts of this repository pass their own tests.", 1, 1, ".",
              "python3 -m unittest discover -s scripts/tests", cap="scripts"),
        Check("test-tools", "Test suites", "The scripts that build and test the packages pass their own tests.", 2, 2,
              "repos/tools", "python3 -m unittest discover -s tests", cap="scripts"),
        *[test_check(p) for p in ps],
        *[docs_check(p) for p in ps if p in changed],
    ]


def release_checks(top):
    """What a release needs: test every package once on Nix, Haddock docs, packaging, and pod/native OS smoke tests."""
    store, ps = "repos/haskoin-store", packages(top)
    checks = []

    def add(group, name, proves, memory, cores, command, folder=store, **more):
        checks.append(Check(name, group, proves, memory, cores, folder, command, **more))

    whole = "The whole project"
    add(whole, "nix-checks", "Every package builds with Nix and passes its suite there (tested once).", 10, 8,
        "nix flake check --max-jobs 2 --cores 4 --print-build-logs --keep-going '.?submodules=1'", ".", kind="nix",
        cap="nix")
    add(whole, "nix-indexer", "haskoin-indexer builds with Nix and passes its full suite.", 6, 4,
        "nix build --max-jobs 2 --cores 4 --print-build-logs --no-link '.?submodules=1#haskoin-indexer'", ".",
        kind="nix", cap="nix")
    add(whole, "nix-wallet", "haskoin-wallet builds with Nix and passes its full suite against haskoin-store.", 8, 6,
        "nix build --max-jobs 2 --cores 4 --print-build-logs --no-link '.?submodules=1#haskoin-wallet'", ".",
        needs=("nix-checks",), kind="nix", cap="nix")
    add(whole, "pins", "Nix and Stack use the versions of nodes and libraries that the tests expect.", 3, 2,
        "scripts/release-tests pins", cap="nix")
    add(whole, "mirror-model", "The larger worlds of the mempool mirror's model checker pass.", 4, 4,
        "scripts/release-tests mirror-model", cap="nix")
    add(whole, "shuffled-listings", "The specs that list folders pass under shuffled readdir orders.", 6, 4,
        "scripts/release-tests shuffled-listings --orders 8", cap="nix")

    checks.extend([
        Check("test-scripts", "Test suites", "The scripts of this repository pass their own tests.", 1, 1, ".",
              "python3 -m unittest discover -s scripts/tests", cap="scripts"),
        Check("test-tools", "Test suites", "The scripts that build and test the packages pass their own tests.", 2, 2,
              "repos/tools", "python3 -m unittest discover -s tests", cap="scripts"),
        *[replace(docs_check(p), after=()) for p in ps],
    ])

    containers = "Distribution packages in containers"
    add(containers, "packages-build", "The packages build for every target.", 6, 4, "packaging/check packages-build",
        cap="pkg")
    add(containers, "packages-repo", "The signed repository is right.", 4, 4, "packaging/check packages-repo",
        needs=("packages-build",), cap="pkg")
    for name, proves in (("publish", "Publishing works, against stand-ins."), ("hooks", "The release hooks work.")):
        add(containers, "packages-" + name, proves, 4, 4, "packaging/check packages-" + name,
            needs=("packages-repo",), cap="pkg")
    listed = (top / store / "packaging/targets").read_text()
    for target in re.findall(r"^([a-z][a-z0-9]*)\s", listed, re.M):
        add(containers, "packages-install-" + target, "Add the repository, install, upgrade, remove and purge.", 3, 2,
            f'packaging/check "packages-install {target}"', needs=("packages-repo",), cap="pkg")

    machines = "Installing in fresh virtual machines"

    def machine(name, proves, command, memory=4, cores=4, locks=(), after=(), cap="vm"):
        add(machines, name, proves, memory, cores, "scripts/release-tests " + command,
            locks=locks, after=after, kind="vm", cap=cap)

    machine("pod-user-ubuntu", "The rootless user pod works, survives reboot, auto-updates, and keeps volumes on Ubuntu 26.04.", "pod-vm ubuntu")
    machine("pod-system-fedora", "The system pod works, survives reboot, auto-updates, and has zero SELinux denials on Fedora 45.", "pod-vm fedora")
    machine("pod-valkey-ubuntu", "Two stores share a password-protected host Valkey on Ubuntu 26.04.", "pod-valkey-vm")
    machine("pod-smoke-debian", "The system pod starts and answers /health on Debian 14 (Forky).", "pod-smoke debian")
    machine("install-user-ubuntu", "The one-line installer sets up rootless Podman, pods, and --outside on Ubuntu 26.04.", "pod-install-vm ubuntu")
    machine("install-tumbleweed", "The one-line installer brings Podman and the pod on openSUSE Tumbleweed.", "pod-install-vm tumbleweed")
    for target, label in (("forky", "Debian 14 (Forky)"), ("resolute", "Ubuntu 26.04"), ("fedora45", "Fedora 45")):
        machine("package-" + target, f"The distribution packages install, run, survive reboot, upgrade and remove on {label}.",
                f"package-vm {target}", 6)
    machine("outside", "An outside host Valkey and node work with ACLs, SELinux labels and firewall on Fedora 45.", "outside-vm fedora", 6)
    machine("coreos", "On Fedora CoreOS the pod starts at the first boot (SELinux enforcing).", "coreos-vm")
    machine("microos", "On openSUSE MicroOS the pod starts at the first boot.", "microos-vm")
    machine("nixos", "The NixOS module runs node, Valkey and store.", "nixos-native", 4)
    for distro in ("fedora", "ubuntu"):
        machine("native-nix-" + distro, "The store from Nix runs natively without a container.",
                f"native-vm {distro} --nix --allow-compile --memory 4 --cpus 4", 4)

    bench = "Benchmarks"
    add(bench, "bench-import", "Block-import throughput on the Nix-built -O2 binary.", 6, 4,
        "scripts/release-tests bench-import", alone=True, measure=True, cap="nix")
    add(bench, "bench-web", "Web API throughput and latency under wrk against Valkey.", 6, 4,
        "scripts/release-tests bench-web 1000 3s 8", alone=True, measure=True, cap="nix")
    return checks


SETS = {"merge": merge_checks, "release": release_checks}


def adapt_for_cells(checks):
    """Route every check through bin/cells VMs (zero local Nix, GHCup, Stack, Cabal, Podman, or ci-local)."""
    out = []
    has_dev_tests = any(c.id.startswith("test-") and c.id not in ("test-scripts", "test-tools") for c in checks)
    has_test_scripts = any(c.id == "test-scripts" for c in checks)
    dev_after = ("test-scripts",) if (has_test_scripts and has_dev_tests) else ()
    has_stack = any(c.id == "stack-build" for c in checks)

    def vm_cmd(args):
        return "python3 scripts/cells_vm.py " + " ".join(shlex.quote(str(a)) for a in args)

    heavy_avoid = {
        "nix-checks", "nix-indexer", "nix-wallet", "nixos", "native-nix-fedora", "native-nix-ubuntu",
        "mirror-model", "shuffled-listings", "bench-import", "bench-web",
        "package-forky", "package-resolute", "package-fedora45", "outside",
    }
    for c in checks:
        avoid = "prefer" if (c.id in heavy_avoid or c.id.startswith("docs-")) else "false"
        base_env = tuple(
            x for x in c.env
            if not x.startswith(("HASKOIN_VM_BACKEND=", "HASKOIN_CONTAINER_BACKEND=", "HASKOIN_CELLS_AVOID_PRODUCTION="))
        ) + ("HASKOIN_VM_BACKEND=cells", f"HASKOIN_CELLS_AVOID_PRODUCTION={avoid}")
        if c.group == "Installing in fresh virtual machines":
            extra_needs = c.needs
            if c.id == "native-store-fedora" and has_stack and "stack-build" not in extra_needs:
                extra_needs = (*extra_needs, "stack-build")
            elif c.id == "native-store-ubuntu" and any(x.id == "suite-ubuntu" for x in checks) and "suite-ubuntu" not in extra_needs:
                extra_needs = (*extra_needs, "suite-ubuntu")
            elif c.id in ("nixos", "native-nix-fedora", "native-nix-ubuntu",
                          "pod-user-ubuntu", "pod-system-fedora", "pod-valkey-ubuntu",
                          "pod-smoke-ubuntu", "pod-smoke-fedora", "pod-smoke-debian", "coreos",
                          "package-forky", "package-resolute", "package-fedora45", "outside") and "nix-checks" not in extra_needs:
                extra_needs = (*extra_needs, "nix-checks")
            prio = (
                100 if c.id == "package-forky" else
                95 if c.id == "nixos" else
                70 if c.id in ("microos", "native-nix-fedora", "native-nix-ubuntu") else
                60
            )
            vm_env = base_env + (f"HASKOIN_CELLS_PRIORITY={prio}",)
            out.append(replace(c, memory=1, cores=1, kind="other", locks=(), needs=extra_needs, env=vm_env))
        elif c.id == "stack-build":
            out.append(replace(c, folder=".", command=vm_cmd(["stack-build"]),
                               memory=1, cores=1, kind="other", locks=(), env=base_env))
        elif c.id == "nix-checks":
            out.append(replace(c, folder=".", command=vm_cmd(["nix-checks"]),
                               memory=1, cores=1, kind="other", locks=(), env=base_env))
        elif c.id in ("nix-indexer", "nix-wallet"):
            pkg = "haskoin-" + c.id.removeprefix("nix-")
            out.append(replace(c, folder=".", command=vm_cmd(["nix-pkg", pkg]),
                               memory=1, cores=1, kind="other", locks=(), env=base_env))
        elif c.id == "suite-ubuntu":
            out.append(replace(c, folder=".", command=vm_cmd(["suite-ubuntu"]),
                               memory=1, cores=1, kind="other", locks=(), env=base_env))
        elif c.id == "pins":
            if has_stack:
                cmd = vm_cmd(["run-built", "--layer", "stack", "--folder", c.folder, "--name", c.id,
                              "--vcpus", "2", "--memory", "4", "--network", "internet", c.command])
                out.append(replace(c, folder=".", command=cmd, needs=("stack-build",),
                                   memory=1, cores=1, kind="other", locks=(), env=base_env,
                                   batch="batch-release-small", batch_cmd=c.command, batch_folder=c.folder,
                                   batch_layer="stack", batch_network="internet", batch_parallel=4,
                                   batch_vcpus=4, batch_memory=4))
            else:
                cmd = vm_cmd(["run-built", "--layer", "dev", "--folder", c.folder, "--name", c.id,
                              "--vcpus", "2", "--memory", "4", "--network", "internet", c.command])
                out.append(replace(c, folder=".", command=cmd,
                                   memory=1, cores=1, kind="other", locks=(), env=base_env,
                                   batch="batch-fast", batch_cmd=c.command, batch_folder=c.folder,
                                   batch_layer="toolchain", batch_network="internet", batch_parallel=3,
                                   batch_vcpus=4, batch_memory=4))
        elif c.id == "mirror-model":
            if has_stack:
                cmd = vm_cmd(["run-built", "--layer", "stack", "--folder", c.folder, "--name", c.id,
                              "--vcpus", "4", "--memory", "4", c.command])
                out.append(replace(c, folder=".", command=cmd, needs=("stack-build",),
                                   memory=1, cores=1, kind="other", locks=(), env=base_env))
            else:
                inner = "nix develop --accept-flake-config '/var/lib/haskoin?submodules=1#haskoin-store' --command scripts/release-tests mirror-model"
                cmd = vm_cmd(["run-built", "--layer", "toolchain", "--folder", c.folder, "--name", c.id,
                              "--vcpus", "6", "--memory", "6", "--network", "internet", inner])
                out.append(replace(c, folder=".", command=cmd,
                                   memory=1, cores=1, kind="other", locks=(), env=base_env))
        elif c.id.startswith("release-"):
            pkg = c.id.removeprefix("release-")
            net = "internet" if pkg == "testbed" else "none"
            if pkg == "haskoin-store":
                vcpus, mem, inner = 6, 6, "haskell-dev test --stack --no-build --jobs 3"
            elif pkg in ("warpy", "warpy-server"):
                vcpus, mem, inner = 4, 4, "haskell-dev test --stack --no-build --jobs 2"
            else:
                vcpus, mem, inner = 4, 4, "haskell-dev test --stack --no-build --jobs $HASKOIN_VM_JOBS"
            cmd = vm_cmd(["run-built", "--layer", "stack", "--folder", c.folder, "--name", c.id,
                          "--vcpus", str(vcpus), "--memory", str(mem), "--network", net, inner])
            batch_kw = ({"batch": "batch-release-small", "batch_cmd": inner, "batch_folder": c.folder,
                         "batch_layer": "stack", "batch_network": net, "batch_parallel": 4,
                         "batch_vcpus": 4, "batch_memory": 4}
                        if pkg != "haskoin-store" else {})
            out.append(replace(c, folder=".", command=cmd, needs=("stack-build",),
                               memory=1, cores=1, kind="other", locks=(), env=base_env, **batch_kw))
        elif c.id in ("bench-import", "bench-web"):
            inner = "WARMUP=1s scripts/release-tests bench-web 1000 3s 8" if c.id == "bench-web" else c.command
            blayer = "stack" if has_stack else "toolchain"
            bnet = "none" if has_stack else "internet"
            bneeds = ("stack-build",) if has_stack else ()
            args = ["run-built", "--layer", blayer, "--folder", c.folder, "--name", c.id,
                    "--vcpus", "4", "--memory", "6", "--network", bnet]
            if c.id == "bench-web":
                args.append("--valkey")
            args.append(inner)
            out.append(replace(c, folder=".", command=vm_cmd(args), needs=bneeds,
                               memory=1, cores=1, kind="other", locks=(), env=base_env,
                               batch="batch-bench", batch_cmd=inner, batch_folder=c.folder,
                               batch_layer=blayer, batch_network=bnet, batch_parallel=1,
                               batch_valkey=True, batch_vcpus=4, batch_memory=6))
        elif c.id == "test-scripts":
            cmd = vm_cmd(["run-built", "--layer", "dev", "--folder", ".", "--name", c.id,
                          "--vcpus", "2", "--memory", "4", c.command])
            bname = "batch-dev-small" if has_dev_tests else "batch-fast"
            blayer = "dev" if has_dev_tests else "toolchain"
            bnet = "none" if has_dev_tests else "internet"
            out.append(replace(c, folder=".", command=cmd,
                               memory=1, cores=1, kind="other", locks=(), env=base_env,
                               batch=bname, batch_cmd=c.command, batch_folder=".",
                               batch_layer=blayer, batch_network=bnet, batch_parallel=4,
                               batch_vcpus=4, batch_memory=4))
        elif c.id == "test-tools":
            cmd = vm_cmd(["run-built", "--layer", "dev", "--folder", c.folder, "--name", c.id,
                          "--vcpus", "2", "--memory", "4", c.command])
            bname = "batch-dev-small" if has_dev_tests else "batch-fast"
            blayer = "dev" if has_dev_tests else "toolchain"
            bnet = "none" if has_dev_tests else "internet"
            out.append(replace(c, folder=".", command=cmd, after=dev_after,
                               memory=1, cores=1, kind="other", locks=(), env=base_env,
                               batch=bname, batch_cmd=c.command, batch_folder=c.folder,
                               batch_layer=blayer, batch_network=bnet, batch_parallel=4,
                               batch_vcpus=4, batch_memory=4))
        elif c.id.startswith("test-"):
            pkg = c.id.removeprefix("test-")
            net = "internet" if pkg == "testbed" else "none"
            if pkg == "haskoin-store":
                vcpus, mem, inner = 6, 6, "haskell-dev test --jobs 3"
            elif pkg in ("warpy", "warpy-server"):
                vcpus, mem, inner = 4, 4, "haskell-dev test --jobs 2"
            else:
                vcpus, mem, inner = 4, 4, "haskell-dev test --jobs $HASKOIN_VM_JOBS"
            cmd = vm_cmd(["run-built", "--layer", "dev", "--folder", c.folder, "--name", c.id,
                          "--vcpus", str(vcpus), "--memory", str(mem), "--network", net, inner])
            batch_kw = ({"batch": "batch-dev-small", "batch_cmd": inner, "batch_folder": c.folder,
                         "batch_layer": "dev", "batch_network": net, "batch_parallel": 4,
                         "batch_vcpus": 4, "batch_memory": 4}
                        if pkg not in ("haskoin-store", "testbed") else {})
            out.append(replace(c, folder=".", command=cmd, after=dev_after,
                               memory=1, cores=1, kind="other", locks=(), env=base_env, **batch_kw))
        elif c.id.startswith("docs-"):
            cmd = vm_cmd(["run-built", "--layer", "dev", "--folder", c.folder, "--name", c.id,
                          "--vcpus", "2", "--memory", "4", c.command])
            dlayer = "dev" if has_dev_tests else "toolchain"
            out.append(replace(c, folder=".", command=cmd, after=dev_after,
                               memory=1, cores=1, kind="other", locks=(), env=base_env,
                               batch="batch-docs", batch_cmd=c.command, batch_folder=c.folder,
                               batch_layer=dlayer, batch_network="none", batch_parallel=3,
                               batch_vcpus=4, batch_memory=4))
        elif c.id == "shuffled-listings":
            if has_stack:
                cmd = vm_cmd(["run-built", "--layer", "stack", "--folder", c.folder, "--name", c.id,
                              "--vcpus", "4", "--memory", "4",
                              "scripts/release-tests shuffled-listings --stack --orders 8 --jobs $HASKOIN_VM_JOBS"])
                out.append(replace(c, folder=".", command=cmd, needs=("stack-build",),
                                   memory=1, cores=1, kind="other", locks=(), env=base_env))
            else:
                cmd = vm_cmd(["run-built", "--layer", "toolchain", "--folder", c.folder, "--name", c.id,
                              "--vcpus", "6", "--memory", "8", "--network", "internet",
                              "scripts/release-tests shuffled-listings --orders 8 --jobs $HASKOIN_VM_JOBS"])
                out.append(replace(c, folder=".", command=cmd,
                                   memory=1, cores=1, kind="other", locks=(), env=base_env))
        elif c.id in ("packages-build", "packages-repo"):
            cmd = vm_cmd(["pkg-check", c.id])
            out.append(replace(c, folder=".", command=cmd,
                               memory=1, cores=1, kind="other", locks=(), env=base_env))
        elif c.id in ("packages-publish", "packages-hooks"):
            cmd = vm_cmd(["pkg-check", c.id])
            out.append(replace(c, folder=".", command=cmd,
                               memory=1, cores=1, kind="other", locks=(), env=base_env,
                               batch="batch-pkg-a", batch_cmd=c.id, batch_folder=c.folder,
                               batch_layer="pkg", batch_network="internet", batch_parallel=4,
                               batch_vcpus=4, batch_memory=4))
        elif c.id.startswith("packages-install-"):
            target = c.id.removeprefix("packages-install-")
            cmd = vm_cmd(["pkg-check", "packages-install", target])
            bname = "batch-pkg-a" if target in ("forky", "sid") else "batch-pkg-b"
            out.append(replace(c, folder=".", command=cmd,
                               memory=1, cores=1, kind="other", locks=(), env=base_env,
                               batch=bname, batch_cmd=f"packages-install {target}", batch_folder=c.folder,
                               batch_layer="pkg", batch_network="internet", batch_parallel=4,
                               batch_vcpus=4, batch_memory=4))
        else:
            out.append(replace(c, memory=1, cores=1, kind="other", env=base_env))
    return out


# ---- the results ----


class Results:
    """The results for one state of the files: results.json, notes.json and logs/."""

    def __init__(self, top, key):
        common = Path(git(top, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        self.folder = common / "run-checks" / key
        self.lock = None

    def read(self, name):
        try:
            return json.loads((self.folder / name).read_text())
        except FileNotFoundError:
            return {}

    def write(self, name, value):
        self.folder.mkdir(parents=True, exist_ok=True)
        new = self.folder / (name + ".new")
        new.write_text(json.dumps(value, indent=1))
        new.replace(self.folder / name)

    def claim(self):
        """Be the only run for this state, until the program ends."""
        self.folder.mkdir(parents=True, exist_ok=True)
        self.lock = open(self.folder / "lock", "w")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.lock.close()
            raise Problem("another run of these checks, for these files, has not ended") from None

    def running(self):
        """Whether a run goes on now."""
        try:
            with open(self.folder / "lock") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                return False
        except FileNotFoundError:
            return False
        except BlockingIOError:
            return True

    def tries(self, check):
        return self.read("results.json").get(check.id, [])

    def status(self, check):
        """waiting, running, passed, failed, measured, void (files changed meanwhile) or stopped (no exit code)."""
        tries = self.tries(check)
        if not tries:
            return "waiting"
        if tries[-1]["status"] == "running" and not self.running():
            return "stopped"
        return tries[-1]["status"]

    def missing(self, checks):
        return [c for c in checks if self.status(c) not in ("passed", "measured")]


def summary(log):
    """What a test program says of itself: the count of its tests."""
    found = re.findall(r"\d+ examples?, \d+ failures?(?:, \d+ pending)?|^Ran \d+ tests?", log, re.M)
    return found[-1] if found else ""


# ---- running them ----


def meminfo_gb(field):
    """A /proc/meminfo field in whole GB, or None."""
    try:
        found = re.search(rf"^{field}:\s+(\d+) kB$", Path("/proc/meminfo").read_text(), re.M)
    except FileNotFoundError:
        return None
    return int(found[1]) // 2**20 if found else None


def free_memory():
    """The memory that programs can still take, in whole GB."""
    gb = meminfo_gb("MemAvailable")
    if gb is None:
        raise Problem("cannot tell how much memory is free here: say it with --memory")
    return gb


def total_memory():
    """Total physical memory of this host, in whole GB."""
    gb = meminfo_gb("MemTotal")
    if gb is None:
        return free_memory()
    return gb


def default_memory():
    """Conservative default host budget derived from total RAM (stable across simultaneous workspaces)."""
    return min(16, max(4, total_memory() // 2))


def default_cores():
    """Conservative default core budget leaving headroom for the desktop."""
    return min(16, max(2, (os.cpu_count() or 4) * 2 // 3))


def slots_dir():
    env = os.environ.get("HASKOIN_SLOTS_DIR")
    if env:
        return Path(env)
    cache = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return cache / "haskoin-work" / "slots"


def systemd_slice_available():
    if os.environ.get("HASKOIN_NO_SYSTEMD"):
        return False
    if not (shutil.which("systemd-run") and shutil.which("systemctl")):
        return False
    r = subprocess.run(["systemctl", "--user", "is-system-running"], capture_output=True, text=True)
    return r.stdout.strip() in ("running", "degraded")


def configure_slice(memory_gb):
    """Apply runtime memory caps to background-haskoin.slice (inherits background.slice CPUWeight=30)."""
    subprocess.run(["systemctl", "--user", "set-property", "--runtime", SLICE,
                    f"MemoryHigh={memory_gb}G", f"MemoryMax={memory_gb + 2}G", "MemorySwapMax=1G"],
                   capture_output=True, text=True)


def child_env(extra, kind, use_slice):
    env = dict(os.environ)
    for item in extra:
        k, _, v = item.partition("=")
        env[k] = v
    nix_jobs, nix_cores = (2, 4) if kind == "nix" else (1, 4)
    prev = env.get("NIX_CONFIG", "").strip()
    cap = f"max-jobs = {nix_jobs}\ncores = {nix_cores}"
    env["NIX_CONFIG"] = f"{prev}\n{cap}" if prev else cap
    if use_slice:
        env["HASKOIN_CGROUP_SLICE"] = SLICE
    return env


class HostBudget:
    """Host-wide resource ledger shared across all workspaces and `hold` calls via flock files."""

    def __init__(self, folder=None):
        self.folder = Path(folder) if folder else slots_dir()
        self.seq = 0

    def _scan_live(self):
        live = []
        for path in sorted(self.folder.glob("slot-*.json")):
            try:
                fd = os.open(path, os.O_RDWR)
            except FileNotFoundError:
                continue
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                try:
                    live.append(json.loads(path.read_text()))
                except (FileNotFoundError, ValueError):
                    pass
                continue
            # Lock succeeded: owner and all children holding the FD are gone.
            try:
                path.unlink(missing_ok=True)
            finally:
                os.close(fd)
        return live

    def try_claim(self, check_id, memory_need, cores_need, kind, alone, budget_mem, budget_cores,
                  max_vms=MAX_VMS, max_nix=MAX_NIX, reserve_gb=HOST_RESERVE_GB):
        self.folder.mkdir(parents=True, exist_ok=True)
        with open(self.folder / "master.lock", "a+") as master:
            fcntl.flock(master, fcntl.LOCK_EX)
            try:
                live = self._scan_live()
                if any(s.get("alone") for s in live):
                    return None, "an exclusive check is running on this host"
                if alone and live:
                    return None, f"waiting for {len(live)} host slot(s) before exclusive check"
                used_mem = sum(s.get("memory", 0) for s in live)
                used_cores = sum(s.get("cores", 0) for s in live)
                used_vms = sum(1 for s in live if s.get("kind") == "vm")
                used_nix = sum(1 for s in live if s.get("kind") == "nix")
                if live:
                    if used_mem + memory_need > budget_mem:
                        return None, f"host memory budget {used_mem}+{memory_need}/{budget_mem} GB"
                    if used_cores + cores_need > budget_cores:
                        return None, f"host core budget {used_cores}+{cores_need}/{budget_cores}"
                    if kind == "vm" and used_vms >= max_vms:
                        return None, f"host VM cap {used_vms}/{max_vms}"
                    if kind == "nix" and used_nix >= max_nix:
                        return None, f"host Nix build cap {used_nix}/{max_nix}"
                if not os.environ.get("HASKOIN_NO_MEM_GATE"):
                    avail = meminfo_gb("MemAvailable")
                    if avail is not None:
                        now = time.time()
                        recent = sum(s.get("memory", 0) for s in live if now - s.get("began", 0) < RECENT_SECONDS)
                        if live and avail - recent < memory_need + reserve_gb:
                            return None, (f"MemAvailable {avail} GB (recent {recent} GB) < "
                                          f"{memory_need}+{reserve_gb} GB reserve")
                        if not live and avail < reserve_gb:
                            return None, f"MemAvailable {avail} GB < {reserve_gb} GB host reserve"
                self.seq += 1
                slot_path = self.folder / f"slot-{os.getpid()}-{self.seq}.json"
                fd = os.open(slot_path, os.O_CREAT | os.O_RDWR | os.O_TRUNC, 0o600)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                payload = json.dumps({"id": check_id, "memory": memory_need, "cores": cores_need,
                                      "kind": kind, "alone": alone, "began": time.time()}).encode()
                os.write(fd, payload)
                os.set_inheritable(fd, True)
                return (slot_path, fd), None
            finally:
                fcntl.flock(master, fcntl.LOCK_UN)

    def release(self, slot):
        slot_path, fd = slot
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            slot_path.unlink(missing_ok=True)
        except OSError:
            pass


def pack_batches(checks):
    """Group 2+ checks sharing a batch name into one synthetic VM check, rewriting after/needs."""
    groups = {}
    for c in checks:
        if c.batch:
            groups.setdefault(c.batch, []).append(c)
    active = {name: ms for name, ms in groups.items() if len(ms) >= 2}
    if not active:
        return list(checks)
    member_to_batch = {m.id: name for name, ms in active.items() for m in ms}

    def remap(refs, self_id=None):
        seen = []
        for r in refs:
            mapped = member_to_batch.get(r, r)
            if mapped != self_id and mapped not in seen:
                seen.append(mapped)
        return tuple(seen)

    out, emitted = [], set()
    for c in checks:
        bname = member_to_batch.get(c.id)
        if bname:
            if bname in emitted:
                continue
            emitted.add(bname)
            ms = active[bname]
            # Put heaviest items first so parallel batch workers don't leave a long straggler at the tail.
            if bname == "batch-docs":
                ms = sorted(ms, key=lambda m: (0 if "haskoin-store" in m.id else 1, m.id))
            elif bname in ("batch-dev-small", "batch-release-small"):
                ms = sorted(ms, key=lambda m: (0 if "testbed" in m.id else 1, m.id))
            elif bname == "batch-pkg-a":
                ms = sorted(ms, key=lambda m: (0 if "sid" in m.id else 1, m.id))
            layer = ms[0].batch_layer
            net = "internet" if any(m.batch_network == "internet" for m in ms) else "none"
            par = max(m.batch_parallel for m in ms)
            valkey = any(m.batch_valkey for m in ms)
            vcpus = max(m.batch_vcpus for m in ms)
            mem = max(m.batch_memory for m in ms)
            alone = any(m.alone for m in ms)
            needs = remap([n for m in ms for n in m.needs], bname)
            after = remap([a for m in ms for a in m.after], bname)
            out.append(Check(
                bname, ms[0].group, f"Batch of {len(ms)} checks.", 1, 1, ".", "",
                after=after, needs=needs, alone=alone, kind="other", env=ms[0].env,
                batch=bname, batch_layer=layer, batch_network=net, batch_parallel=par,
                batch_valkey=valkey, batch_vcpus=vcpus, batch_memory=mem, members=tuple(ms),
            ))
        else:
            out.append(replace(c, after=remap(c.after), needs=remap(c.needs)))
    return out


def run(top, key, checks, results, memory, cores, say=print, use_cells=False):
    """Run the checks in every order that their needs, locks and host-wide budgets allow. The ids that did not pass."""
    done = results.read("results.json")
    scheduled = pack_batches(checks) if use_cells else list(checks)
    waiting, live, bad, bad_units = list(scheduled), {}, [], set()
    ids = {c.id for c in scheduled}
    budget = HostBudget()
    use_slice = False if use_cells else systemd_slice_available()
    if use_slice:
        configure_slice(memory)
    last_reason = None

    def eligible(c):
        ended = ids - {w.id for w in waiting} - {item[0].id for item in live.values()}
        if any(x in ids and x not in ended for x in c.after + c.needs):
            return False
        if any(set(c.locks) & set(item[0].locks) for item in live.values()):
            return False
        if c.alone or any(item[0].alone for item in live.values()):
            return not live and not any(not w.alone for w in waiting)
        return True

    def start(c, slot, pool):
        logs_dir = results.folder / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        batch_tmp, batch_log = None, None
        if c.members:
            batch_tmp = Path(tempfile.mkdtemp(prefix=f"{c.id}-", dir=logs_dir))
            spec_path = batch_tmp / "spec.json"
            out_dir = batch_tmp / "out"
            out_dir.mkdir()
            spec = [{"id": m.id, "folder": m.batch_folder, "command": m.batch_cmd} for m in c.members]
            spec_path.write_text(json.dumps(spec, indent=2))
            log = batch_log = logs_dir / f"{c.id}.{int(time.time())}.log"
            batch_args = [
                "run-batch", "--layer", c.batch_layer, "--spec", str(spec_path),
                "--out", str(out_dir), "--name", c.id,
                "--vcpus", str(c.batch_vcpus), "--memory", str(c.batch_memory),
                "--network", c.batch_network, "--parallel", str(c.batch_parallel),
            ]
            if c.batch_valkey:
                batch_args.append("--valkey")
            cmd_str = "python3 scripts/cells_vm.py " + " ".join(shlex.quote(str(a)) for a in batch_args)
            now = time.time()
            for m in c.members:
                tries = done.setdefault(m.id, [])
                mlog = logs_dir / f"{m.id}.{len(tries) + 1}.log"
                tries.append({"status": "running", "began": now, "log": str(mlog)})
        else:
            tries = done.setdefault(c.id, [])
            log = logs_dir / f"{c.id}.{len(tries) + 1}.log"
            cmd_str = c.command
            tries.append({"status": "running", "began": time.time(), "log": str(log)})
        cmd = ["bash", "--norc", "-c", cmd_str]
        if use_slice:
            cmd = ["systemd-run", "--user", "--scope", "--quiet", f"--slice={SLICE}", "--"] + cmd
        with open(log, "w") as out:
            # --norc: over SSH bash would read ~/.bashrc again, and the check would not have the PATH of this run.
            process = subprocess.Popen(cmd, cwd=top / c.folder, env=child_env(c.env, c.kind, use_slice),
                                       stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                       start_new_session=True, pass_fds=(slot[1],))
        live[pool.submit(process.wait)] = (c, process, slot, batch_tmp, batch_log)
        results.write("results.json", done)
        say(f"started  {c.id}" + (f" ({len(c.members)} checks)" if c.members else ""))

    def end(c, code, batch_tmp, batch_log):
        same = state(top) == key and not uncommitted(top, untracked=False)
        if c.members:
            out_dir = batch_tmp / "out"
            batch_res = {}
            res_file = out_dir / "results.json"
            if code == 0 and res_file.is_file():
                try:
                    batch_res = json.loads(res_file.read_text())
                except ValueError:
                    batch_res = {}
            for m in c.members:
                this = done[m.id][-1]
                mlog = Path(this["log"])
                src_log = out_dir / f"{m.id}.log"
                if code == 0 and m.id in batch_res:
                    if src_log.is_file():
                        shutil.copy2(src_log, mlog)
                    else:
                        shutil.copy2(batch_log, mlog)
                    mrc = batch_res[m.id]["rc"]
                    msec = batch_res[m.id]["seconds"]
                else:
                    shutil.copy2(batch_log, mlog)
                    mrc = code or 1
                    msec = round(time.time() - this["began"])
                this["status"] = "failed" if mrc else "void" if not same else "measured" if m.measure else "passed"
                this["seconds"] = msec
                this["says"] = summary(mlog.read_text(errors="replace"))
                say(f"{this['status']:8} {m.id}, {this['seconds']} s" + (f", {mlog}" if mrc else ""))
                if this["status"] in ("failed", "void"):
                    bad.append(m.id)
                    bad_units.add(c.id)
            results.write("results.json", done)
            shutil.rmtree(batch_tmp, ignore_errors=True)
            return
        this = done[c.id][-1]
        this["status"] = "failed" if code else "void" if not same else "measured" if c.measure else "passed"
        this["seconds"] = round(time.time() - this["began"])
        this["says"] = summary(Path(this["log"]).read_text(errors="replace"))
        results.write("results.json", done)
        say(f"{this['status']:8} {c.id}, {this['seconds']} s" + (f", {this['log']}" if code else ""))
        if this["status"] in ("failed", "void"):
            bad.append(c.id)
            bad_units.add(c.id)

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(scheduled) or 1) as pool:
        try:
            while waiting or live:
                started_any = False
                block_reason = None
                for c in list(waiting):
                    lost = [n for n in c.needs if n in bad_units]
                    if lost:
                        waiting.remove(c)
                        bad_units.add(c.id)
                        for m in (c.members or (c,)):
                            bad.append(m.id)
                            say(f"not run  {m.id}: it needs {', '.join(lost)}")
                    elif eligible(c):
                        slot, reason = budget.try_claim(c.id, c.memory, c.cores, c.kind, c.alone, memory, cores)
                        if slot is not None:
                            waiting.remove(c)
                            start(c, slot, pool)
                            started_any = True
                            last_reason = None
                        elif block_reason is None and reason:
                            block_reason = f"{c.id}: {reason}"
                if not started_any and block_reason and block_reason != last_reason:
                    say(f"waiting  {block_reason}")
                    last_reason = block_reason
                if live:
                    timeout = 5 if waiting else None
                    done_set, _ = concurrent.futures.wait(live, timeout=timeout,
                                                          return_when=concurrent.futures.FIRST_COMPLETED)
                    for f in done_set:
                        c, _, slot, batch_tmp, batch_log = live.pop(f)
                        budget.release(slot)
                        end(c, f.result(), batch_tmp, batch_log)
                elif waiting:
                    time.sleep(5)
        finally:
            for c, process, slot, batch_tmp, _ in live.values():
                if process.poll() is None:
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                budget.release(slot)
                if batch_tmp is not None:
                    shutil.rmtree(batch_tmp, ignore_errors=True)
    return bad


def hold(args):
    """Run an external heavy command (such as publish-nix-cache) under the same host budget and slice."""
    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        raise Problem("hold needs a command after --")
    budget_mem = args.budget_memory or default_memory()
    budget_cores = args.budget_cores or default_cores()
    use_slice = systemd_slice_available()
    if use_slice:
        configure_slice(budget_mem)
    budget = HostBudget()
    last_reason = None
    while True:
        slot, reason = budget.try_claim(args.name, args.memory, args.cores, args.kind, args.alone,
                                        budget_mem, budget_cores)
        if slot is not None:
            break
        if reason != last_reason:
            print(f"hold({args.name}): waiting ({reason})", file=sys.stderr, flush=True)
            last_reason = reason
        time.sleep(5)
    try:
        extra = tuple(args.env) + ("HASKOIN_HOLD_ACTIVE=1",)
        env = child_env(extra, args.kind, use_slice)
        if use_slice:
            prefix = ["systemd-run", "--user", "--scope", "--quiet", f"--slice={SLICE}"]
            if args.unit:
                prefix.append(f"--unit={args.unit}")
            full = prefix + ["--"] + cmd
        else:
            full = cmd
        return subprocess.run(full, env=env, pass_fds=(slot[1],)).returncode
    finally:
        budget.release(slot)


def choose(checks, results, names):
    """The checks named, or all; without those that passed, except the ones named; with what they need."""
    by_id = {c.id: c for c in checks}
    unknown = [n for n in names if n not in by_id]
    if unknown:
        raise Problem("no such check: " + " ".join(unknown))
    wanted = set(names) or {c.id for c in results.missing(checks)}
    new = wanted
    while new:
        new = {n for w in new for n in by_id[w].needs if results.missing([by_id[n]])} - wanted
        wanted |= new
    return [c for c in checks if c.id in wanted]


# ---- the report ----

ORDER = ("failed", "void", "stopped", "running", "waiting", "measured", "passed")


def duration(seconds):
    s = int(seconds)
    return f"{s} s" if s < 120 else f"{s // 60} min" if s < 7200 else f"{s // 3600} h {s % 3600 // 60} min"


def rows(checks, results):
    notes, found = results.read("notes.json"), []
    for c in checks:
        tries, status = results.tries(c), results.status(c)
        last = tries[-1] if tries else {}
        failed = sum(t["status"] == "failed" for t in tries[:-1])
        remarks = [last.get("says", ""), f"Failed {failed} time(s) before" if failed else "", notes.get(c.id, "")]
        seconds = last.get("seconds", time.time() - last["began"] if status == "running" else None)
        found.append({"id": c.id, "group": c.group, "status": status, "proves": c.proves, "folder": c.folder,
                      "command": c.command, "time": "" if seconds is None else duration(seconds),
                      "log": last.get("log", ""), "remarks": ". ".join(x.rstrip(".") for x in remarks if x)})
    return found


def headline(found):
    good = sum(r["status"] in ("passed", "measured") for r in found)
    bad = sum(r["status"] in ("failed", "void", "stopped") for r in found)
    if good == len(found):
        return f"All {good} checks are done, none failed"
    return f"{good} of {len(found)} checks done, " + (f"{bad} without a pass" if bad else "none failed")


def as_text(title, about, found):
    lines = [f"{title}: {headline(found)}", about, ""]
    for r in sorted(found, key=lambda r: ORDER.index(r["status"])):
        lines.append(f"{r['status']:8} {r['id']:28} {r['time']:>10}  {r['remarks']}".rstrip())
        if r["status"] == "failed":
            lines.append(f"{'':8} {r['log']}")
    return "\n".join(lines) + "\n"


def as_markdown(title, about, found):
    lines = [f"# {title}", "", f"**{headline(found)}.** {about}"]
    for group in dict.fromkeys(r["group"] for r in found):
        lines += ["", f"## {group}", "", "| Check | Result | Time | Proves | Remarks |", "|---|---|---|---|---|"]
        for r in sorted((r for r in found if r["group"] == group), key=lambda r: ORDER.index(r["status"])):
            cells = (r["id"], r["status"], r["time"], r["proves"], r["remarks"])
            lines.append("| " + " | ".join(c.replace("|", "\\|").replace("\n", " ") for c in cells) + " |")
    return "\n".join(lines) + "\n"


STYLE = """
:root { color-scheme: light dark; --line: light-dark(#ddd, #333); --dim: light-dark(#5a5a5a, #a8a8a8);
  --good: light-dark(#11703a, #5fd08c); --bad: light-dark(#c8102e, #ff7a86); --now: light-dark(#0b57c2, #82b4ff) }
body { max-width: 820px; margin: auto; padding: 32px 20px; font: 16px/1.5 system-ui, sans-serif;
  background: light-dark(#fff, #0e0e0e); color: light-dark(#111, #f2f2f2) }
h1 { line-height: 1.1 } h2 { margin-top: 48px } a { color: inherit }
table { width: 100%; border-collapse: collapse } td, th { text-align: left; padding: 6px 8px 6px 0 }
tr, article { border-bottom: 1px solid var(--line) } article { padding: 12px 0 } h3 { margin: 0; font-size: 17px }
p { margin: 4px 0 } code { font-size: 13px; overflow-wrap: anywhere } .dim, .waiting { color: var(--dim) }
.passed, .measured { color: var(--good) } .failed, .void, .stopped { color: var(--bad) } .running { color: var(--now) }
"""


def as_html(title, about, found):
    e = html.escape
    groups = list(dict.fromkeys(r["group"] for r in found))
    table, body = [], []
    for n, g in enumerate(groups):
        mine = sorted((r for r in found if r["group"] == g), key=lambda r: ORDER.index(r["status"]))
        counts = ", ".join(f"<span class='{s}'>{k} {s}</span>" for s in ORDER
                           if (k := sum(r["status"] == s for r in mine)))
        table.append(f"<tr><td><a href='#g{n}'>{e(g)}</a><td>{counts}")
        body.append(f"<h2 id='g{n}'>{e(g)}</h2>")
        for r in mine:
            facts = ". ".join(x for x in (r["time"], r["remarks"]) if x)
            body.append(f"<article id='{e(r['id'])}'><h3>{e(r['id'])} <span class='{r['status']}'>{r['status']}"
                        f"</span></h3><p>{e(r['proves'])}</p>" + (f"<p>{e(facts)}</p>" if facts else "")
                        + f"<p class='dim'><code>{e(r['command'])}</code> in <code>{e(r['folder'])}</code></p>"
                        "</article>")
    return (f"<!DOCTYPE html>\n<html lang='en'><head><meta charset='utf-8'><title>{e(title)}</title>"
            f"<meta name='viewport' content='width=device-width'><style>{STYLE}</style></head><body>"
            f"<h1>{e(headline(found))}</h1><p>{e(title)}. {e(about)}</p><table>{''.join(table)}</table>"
            f"{''.join(body)}</body></html>\n")


def as_json(title, about, found):
    return json.dumps({"title": title, "about": about, "headline": headline(found), "checks": found}, indent=1) + "\n"


FORMATS = {"text": as_text, "markdown": as_markdown, "html": as_html, "json": as_json}


# ---- the command line ----


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="do", required=True)
    for name in ("list", "run", "report"):
        p = commands.add_parser(name)
        p.add_argument("set", choices=SETS)
        if name == "run":
            p.add_argument("ids", nargs="*", metavar="ID")
            p.add_argument("--memory", type=int, metavar="GB")
            p.add_argument("--cores", type=int, metavar="N")
            p.add_argument("--cells", action="store_true",
                           help="run every check in a cells VM (default)")
            p.add_argument("--local", action="store_true",
                           help="run checks locally on this host instead of cells VMs")
        if name == "report":
            p.add_argument("--format", choices=FORMATS, default="text")
            p.add_argument("--out", metavar="FILE")
    p = commands.add_parser("note")
    p.add_argument("id")
    p.add_argument("text")
    p = commands.add_parser("hold")
    p.add_argument("--name", default="hold")
    p.add_argument("--memory", type=int, required=True, metavar="GB")
    p.add_argument("--cores", type=int, required=True, metavar="N")
    p.add_argument("--kind", choices=("other", "vm", "nix"), default="other")
    p.add_argument("--alone", action="store_true")
    p.add_argument("--budget-memory", type=int, metavar="GB")
    p.add_argument("--budget-cores", type=int, metavar="N")
    p.add_argument("--unit", metavar="NAME")
    p.add_argument("--env", action="append", default=[], metavar="KEY=VALUE")
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    o = parser.parse_args(argv)
    if o.do == "hold":
        return hold(o)
    top = workspace()
    key = state(top)
    results = Results(top, key)
    if o.do == "note":
        if o.id not in {c.id for c in merge_checks(top) + release_checks(top)}:
            raise Problem("no such check: " + o.id)
        results.write("notes.json", {**results.read("notes.json"), o.id: o.text})
        return 0
    checks = SETS[o.set](top)
    if o.do == "list":
        for c in checks:
            print(f"{c.id:28} {c.memory:3} GB {c.cores:2} cores  {c.folder}: {c.command}")
        return 0
    if o.do == "report":
        about = (f"Commit {git(top, 'rev-parse', '--short', 'HEAD')}, {time.strftime('%d %b %Y, %H:%M')}.")
        text = FORMATS[o.format](f"Haskoin, checks of a {o.set}", about, rows(checks, results))
        if o.out:
            Path(o.out).write_text(text)
        else:
            print(text, end="")
        return 0
    found = uncommitted(top)
    if found:
        raise Problem("commit first, as the results belong to a commit:\n  " + "\n  ".join(found))
    use_cells = (not o.local
                 and os.environ.get("HASKOIN_VM_BACKEND", "cells").strip().lower() != "local")
    if use_cells:
        local_bin = str(Path.home() / ".local" / "bin")
        if local_bin not in os.environ.get("PATH", "").split(os.pathsep):
            os.environ["PATH"] = local_bin + os.pathsep + os.environ.get("PATH", "")
        lacking = [x for x in ("cells", "genisoimage") if not shutil.which(x)]
        if lacking:
            raise Problem("not on the PATH: " + ", ".join(lacking) + " (cells is in ~/.local/bin)")
        checks = adapt_for_cells(checks)
    else:
        lacking = [x for x in ("haskell-dev", "stack", "nix") if not shutil.which(x)]
        if lacking:
            raise Problem("not on the PATH: " + ", ".join(lacking) + " (haskell-dev is in repos/tools)")
    results.claim()
    chosen = choose(checks, results, o.ids)
    say = lambda x: print(x, flush=True)
    if use_cells:
        # Thin client submission concurrency (independent of submitting host's local CPU count);
        # the cells daemon owns worker placement and RAM/CPU caps across the fleet.
        concurrency = o.cores if o.cores else 16
        memory = concurrency
        cores = concurrency
        os.environ["HASKOIN_NO_MEM_GATE"] = "1"
        print(f"{len(chosen)} checks to run via cells VMs (up to {concurrency} concurrent submissions); "
              f"logs in {results.folder}/logs", flush=True)
    else:
        memory = o.memory or default_memory()
        cores = o.cores or default_cores()
        print(f"{len(chosen)} checks to run locally in {memory} GB and {cores} cores; logs in {results.folder}/logs",
              flush=True)
    # A stop from outside ends the checks too.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    bad = run(top, key, chosen, results, memory, cores, say=say, use_cells=use_cells)
    print("without a pass: " + " ".join(bad) if bad else "all passed")
    return 1 if bad else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Problem as problem:
        sys.exit(f"run_checks: {problem}")
    except KeyboardInterrupt:
        sys.exit(130)
