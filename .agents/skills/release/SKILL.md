---
name: release
description: Release Haskoin packages, from moving the pins to the newest versions, through every release test, to Hackage. Use when the maintainer asks for a release, and before anything is uploaded to Hackage. To only check or only test, use release-check or release-tests.
---
# Release

## Rules

- Release on Hackage only with the maintainer's approval.

Releases are made in batches. Read [releases.md](../../notes/releases.md) first.

1. **Move the pins** to the newest Stackage snapshot, the newest stable Bitcoin Core and Bitcoin Cash Node, and the
   newest stable NixOS branch. No release candidates. haskoin-store's steps for the nodes are in its
   `docs/claude/release-and-style.md`. testbed's nixpkgs and Nix image follow (`scripts/check-nix-pins`).
2. **Check** each package to release: the [release-check](../release-check/SKILL.md) skill.
3. **Test:** every package passes `haskell-dev test` and `haskell-dev docs`, and haskoin-store its long tests (the
   packages, the pod and every installation, its `docs/testing.md`). The
   [release-tests](../release-tests/SKILL.md) skill runs it all. A release goes out when every one of them passes.
4. **Merge** what changed: the [merge-feature](../merge-feature/SKILL.md) skill.
5. **Ask** the maintainer, then release with `haskell-release` of jprupp/tools.
