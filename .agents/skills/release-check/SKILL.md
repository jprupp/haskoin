---
name: release-check
description: Check, without changing anything, that one Haskoin package is ready for Hackage (version, changelog, bounds, pins, tags, Hackage and Stackage). Use before releasing a package. It does not run the release tests.
---
# Is this package ready to release?

You need the package and the version to release. **Read only:** edit, tag, push and upload nothing. Read `AGENTS.md`
first, and the package's own if it has one. The package is in `repos/NAME`.

**The package**
- `package.yaml` and the generated `.cabal` file have the version asked for, and the README names it.
- `CHANGELOG.md` has a dated section for it, and nothing is left under "Unreleased".
- Every dependency has an upper bound. A bound on another package of Haskoin admits the version being released with it.
- Nothing is uncommitted, and master is the same here and on GitHub.
- The version has no tag (`git ls-remote --tags origin`) and is not on Hackage
  (`https://hackage.haskell.org/package/NAME-VERSION` answers 404).

**The pins, in this repository**
- `stack.yaml` names the newest snapshot of its kind (`https://www.stackage.org/download/snapshots.json`). Each of its
  `extra-deps` is a release on Hackage.
- `flake.nix` follows the newest stable NixOS branch, and `flake.lock` is at most a week old.
- For testbed: in `src/Testbed/Internal/Fetch.hs`, nixpkgs and its hash are those of `flake.lock`, and the image of Nix
  is its newest release.
- For haskoin-store: Bitcoin Core and Bitcoin Cash Node are the newest stable releases, no candidates.

**Stackage,** if the package is in the newest nightly. `scripts/stackage_check.py NAME` checks the release that is on
Hackage now; compare the bounds of the one to come by hand.
- Its bounds, those of the tests and benchmarks too, admit the versions in that nightly.
- `build-constraints.yaml` of commercialhaskell/stackage does not cap it, and no open issue there names it.

Report one line for each check: right, or the problem with its file and line. Say which ones you could not check. End
with "ready" or "not ready".
