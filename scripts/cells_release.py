#!/usr/bin/env python3
"""Release Haskoin packages to Hackage using Cells to build all artifacts in parallel.

    scripts/cells_release.py [OPTIONS] [PKG...]

Builds every Hackage source archive (sdist) and documentation archive (haddock) across parallel
Cells VMs, plus haskoin-store's .deb/.rpm release packages and fast packaging checks, while
keeping all signing keys, Hackage credentials, git tag pushes, and package publishing strictly
on the local signing host via repos/tools/haskell-release.

With no PKG arguments, releases all 14 packages in dependency order, skipping any version that
is already live on Hackage with its documentation (unless --dry-run or --again is given).
"""

import argparse
import concurrent.futures
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import cells_vm  # noqa: E402

# All releasable packages in strict Hackage dependency order.
ALL_PACKAGES = (
    "bytewise",
    "murmur3",
    "nqe",
    "secp256k1-haskell",
    "statsd-rupp",
    "testbed",
    "warpy",
    "sediment",
    "warpy-server",
    "haskoin-core",
    "haskoin-client",
    "haskoin-store",
    "haskoin-indexer",
    "haskoin-wallet",
)

# Larger packages get their own Cells VM so nothing bottlenecks the build wave.
HEAVY_PACKAGES = {"haskoin-core", "haskoin-store", "haskoin-indexer", "haskoin-wallet"}


class Problem(Exception):
    """A preflight or release error that stops the release."""


def _git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise Problem(f"git {' '.join(args)} failed in {repo}:\n{r.stderr.strip()}")
    return r.stdout.strip()


def package_info(top, pkg):
    """Return (name, version, commit) from repos/<pkg>/package.yaml and git HEAD."""
    repo = Path(top) / "repos" / pkg
    pyaml = repo / "package.yaml"
    if not pyaml.is_file():
        raise Problem(f"no package.yaml in {repo}")
    text = pyaml.read_text()
    m_name = re.search(r"^name:\s*(\S+)", text, re.M)
    m_ver = re.search(r"^version:\s*(\S+)", text, re.M)
    if not m_name or not m_ver:
        raise Problem(f"no name or version in {pyaml}")
    commit = _git(repo, "rev-parse", "HEAD")
    return m_name.group(1), m_ver.group(1), commit


def _http_status(url):
    req = urllib.request.Request(url, method="HEAD", headers={"Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0


def hackage_status(pkg, version):
    """Return (pkg_code, docs_code) HTTP status codes on Hackage."""
    base = f"https://hackage.haskell.org/package/{pkg}-{version}"
    return _http_status(f"{base}/{pkg}.cabal"), _http_status(f"{base}/docs/")


def preflight_package(top, pkg, branch="master", dry_run=False):
    """Verify repo state, signature, changelog, and return (name, version, commit)."""
    repo = Path(top) / "repos" / pkg
    name, version, commit = package_info(top, pkg)
    cur_branch = _git(repo, "symbolic-ref", "-q", "--short", "HEAD")
    if cur_branch != branch:
        raise Problem(f"{pkg}: not on {branch} (on {cur_branch})")
    if _git(repo, "status", "--porcelain"):
        raise Problem(f"{pkg}: uncommitted changes or untracked files")
    _git(repo, "fetch", "-q", "origin", branch)
    remote = _git(repo, "rev-parse", f"origin/{branch}")
    if commit != remote:
        raise Problem(f"{pkg}: {branch} is {commit[:8]} locally and {remote[:8]} on origin")
    try:
        _git(repo, "verify-commit", commit)
    except Problem:
        raise Problem(f"{pkg}: commit {commit[:8]} has no valid signature")
    changelog = repo / "CHANGELOG.md"
    pat = re.compile(rf"^## \[?{re.escape(version)}\]?( |$)", re.M)
    if not changelog.is_file() or not pat.search(changelog.read_text()):
        msg = f"{pkg}: CHANGELOG.md has no entry for {version}"
        if dry_run:
            print(f"cells-release: warning: {msg}", file=sys.stderr)
        else:
            raise Problem(msg)
    return name, version, commit


def plan_artifact_batches(pkgs):
    """Group packages into parallel Cells VM batches: heavy ones solo, light ones in <=2 batches."""
    heavy = [p for p in pkgs if p in HEAVY_PACKAGES]
    light = [p for p in pkgs if p not in HEAVY_PACKAGES]
    batches = [(f"rel-{p}", [p], 1) for p in heavy]
    if len(light) <= 5:
        if light:
            batches.append(("rel-libs", light, min(4, len(light))))
    else:
        mid = (len(light) + 1) // 2
        batches.append(("rel-libs-1", light[:mid], min(4, mid)))
        batches.append(("rel-libs-2", light[mid:], min(4, len(light) - mid)))
    return batches


def packages_hook_enabled():
    """Return True if ~/.config/haskoin-store/release.env enables distribution packages."""
    env_file = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "haskoin-store" / "release.env"
    if not env_file.is_file():
        return False
    text = env_file.read_text()
    m = re.search(r"^\s*PACKAGES\s*=\s*(\S+)", text, re.M)
    return bool(m and m.group(1).strip("\"'") == "on")


def haskell_release_state_dir(pkg, version, commit):
    state_root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return state_root / "haskell-release" / f"{pkg}-{version}-{commit[:12]}"


def staging_dir(top):
    state_root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    sid = cells_vm.workspace_state_id(top)
    d = state_root / "haskell-release" / f"cells-{sid}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def build_all_on_cells(top, targets, stage, build_packages=False, again=False):
    """Build missing Hackage sdist+docs and optional haskoin-store .deb/.rpm in parallel on Cells."""
    art_dir = stage / "hackage"
    art_dir.mkdir(parents=True, exist_ok=True)
    missing = []
    for pkg, version, _commit in targets:
        sdist = art_dir / f"{pkg}-{version}.tar.gz"
        docs = art_dir / f"{pkg}-{version}-docs.tar.gz"
        if again or not (sdist.is_file() and docs.is_file()):
            missing.append(pkg)
        else:
            print(f"cells-release: reusing staged Hackage archives for {pkg} {version}")

    pkg_dir = stage / "packages"
    store_target = next(((p, v, c) for p, v, c in targets if p == "haskoin-store"), None)
    need_packages = False
    if build_packages and store_target:
        _, sver, scommit = store_target
        checked = pkg_dir / ".cells-checked"
        info = pkg_dir / "build.info"
        already = (
            not again
            and checked.is_file()
            and info.is_file()
            and f"commit={scommit}" in checked.read_text()
            and f"commit={scommit}" in info.read_text()
        )
        if already:
            print(f"cells-release: reusing staged .deb/.rpm packages for haskoin-store {sver}")
        else:
            need_packages = True

    if not missing and not need_packages:
        return art_dir, (pkg_dir if build_packages and store_target else None)

    batches = plan_artifact_batches(missing)
    jobs_desc = [f"{name}({','.join(ps)})" for name, ps, _ in batches]
    if need_packages:
        jobs_desc.append("release-packages(haskoin-store)")
    print(f"cells-release: launching {len(jobs_desc)} parallel Cells VM(s): {', '.join(jobs_desc)}", flush=True)
    t0 = time.monotonic()

    # Warm toolchain-vm + workspace tarball once before fanning out
    cells_vm.ensure_toolchain_vm(top)
    cells_vm.workspace_tarball(top)

    def run_art(name, ps, par):
        rc = cells_vm.run_hackage_artifacts_vm(
            ps, art_dir, name=name, cpus=4, memory=8, parallel=par, top=top,
        )
        if rc != 0:
            raise Problem(f"Cells VM {name} failed (rc={rc})")

    def run_pkg():
        if pkg_dir.exists():
            shutil.rmtree(pkg_dir)
        _, sver, scommit = store_target
        rc = cells_vm.run_release_packages_vm(scommit, sver, pkg_dir, cpus=4, memory=8, top=top)
        if rc != 0:
            raise Problem(f"Cells VM release-packages failed (rc={rc})")

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(batches) + (1 if need_packages else 0)) as ex:
        futs = [ex.submit(run_art, name, ps, par) for name, ps, par in batches]
        if need_packages:
            futs.append(ex.submit(run_pkg))
        for f in concurrent.futures.as_completed(futs):
            f.result()

    elapsed = round(time.monotonic() - t0)
    print(f"cells-release: Cells build wave finished in {elapsed}s", flush=True)
    return art_dir, (pkg_dir if build_packages and store_target else None)


def seed_store_packages(pkg_dir, version, commit):
    """Copy Cells-built .deb/.rpm packages into haskoin-store's RELEASE_WORK/packages."""
    work = haskell_release_state_dir("haskoin-store", version, commit) / "work"
    dest = work / "packages"
    work.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(pkg_dir, dest)


def run_release(top, targets, art_dir, pkg_dir=None, dry_run=False, again=False, branch="master", account=None):
    """Run repos/tools/haskell-release locally for each target using pre-built Cells artifacts."""
    rel_bin = Path(top) / "repos" / "tools" / "haskell-release"
    if not rel_bin.is_file():
        raise Problem(f"missing {rel_bin}")

    for pkg, version, commit in targets:
        sdist = art_dir / f"{pkg}-{version}.tar.gz"
        docs = art_dir / f"{pkg}-{version}-docs.tar.gz"
        if not sdist.is_file() or not docs.is_file():
            raise Problem(f"missing staged artifacts for {pkg} {version} in {art_dir}")
        if pkg == "haskoin-store" and pkg_dir is not None:
            seed_store_packages(pkg_dir, version, commit)

        cmd = [str(rel_bin), f"--sdist={sdist}", f"--docs={docs}", f"--branch={branch}"]
        if dry_run:
            cmd.append("--dry-run")
        if again:
            cmd.append("--again")
        if account:
            cmd.append(f"--account={account}")
        print(f"=== Releasing {pkg} {version} ===", flush=True)
        r = subprocess.run(cmd, cwd=Path(top) / "repos" / pkg)
        if r.returncode != 0:
            raise Problem(f"haskell-release failed for {pkg} {version} (rc={r.returncode})")


def main(argv=None):
    p = argparse.ArgumentParser(
        description="Build Hackage + packaging release artifacts in parallel on Cells, then sign & upload locally."
    )
    p.add_argument("--dry-run", action="store_true", help="Build artifacts and run before-tag hooks without tagging or uploading.")
    p.add_argument("--again", action="store_true", help="Rebuild staged artifacts and re-run hooks even if already done.")
    p.add_argument("--no-packages", action="store_true", help="Do not build haskoin-store .deb/.rpm packages on Cells.")
    p.add_argument("--branch", default="master", help="Branch to release from (default: master).")
    p.add_argument("--account", default=None, help="Path to hackage.toml account file.")
    p.add_argument("packages", nargs="*", help="Packages to release (default: all 14 in dependency order).")
    args = p.parse_args(argv)

    top = ROOT
    requested = args.packages or list(ALL_PACKAGES)
    unknown = [pkg for pkg in requested if pkg not in ALL_PACKAGES]
    if unknown:
        print(f"cells-release: unknown package(s): {', '.join(unknown)}", file=sys.stderr)
        return 2
    # Preserve canonical dependency order
    ordered = [pkg for pkg in ALL_PACKAGES if pkg in requested]

    try:
        targets = []
        for pkg in ordered:
            name, version, commit = preflight_package(top, pkg, branch=args.branch, dry_run=args.dry_run)
            if not args.dry_run and not args.again:
                pcode, dcode = hackage_status(name, version)
                if pcode == 200 and dcode == 200:
                    print(f"cells-release: {name} {version} is already on Hackage with docs, skipping")
                    continue
            targets.append((name, version, commit))

        if not targets:
            print("cells-release: nothing to release — every requested package is already on Hackage with docs.")
            return 0

        build_packages = (not args.no_packages) and packages_hook_enabled()
        stage = staging_dir(top)
        art_dir, pkg_dir = build_all_on_cells(
            top, targets, stage, build_packages=build_packages, again=args.again,
        )
        run_release(
            top, targets, art_dir, pkg_dir=pkg_dir,
            dry_run=args.dry_run, again=args.again, branch=args.branch, account=args.account,
        )

        if not args.dry_run:
            print("\n=== Hackage Verification ===")
            all_ok = True
            for pkg, version, _ in targets:
                pcode, dcode = hackage_status(pkg, version)
                ok = pcode == 200 and dcode == 200
                all_ok = all_ok and ok
                print(f"  {pkg:20s} {version:10s} pkg={pcode} docs={dcode}")
            if not all_ok:
                raise Problem("one or more packages did not return HTTP 200 on Hackage")
        return 0
    except Problem as e:
        print(f"cells-release: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
