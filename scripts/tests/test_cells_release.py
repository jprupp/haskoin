"""Unit tests for scripts/cells_release.py."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import cells_release  # noqa: E402


class PlanBatchesTests(unittest.TestCase):
    def test_all_14_packages_split_heavy_solo_and_light_into_two_batches(self):
        batches = cells_release.plan_artifact_batches(list(cells_release.ALL_PACKAGES))
        by_name = {name: (pkgs, par) for name, pkgs, par in batches}
        for heavy in ("haskoin-core", "haskoin-store", "haskoin-indexer", "haskoin-wallet"):
            self.assertEqual(by_name[f"rel-{heavy}"], ([heavy], 1))
        self.assertIn("rel-libs-1", by_name)
        self.assertIn("rel-libs-2", by_name)
        all_planned = [p for _, pkgs, _ in batches for p in pkgs]
        self.assertEqual(sorted(all_planned), sorted(cells_release.ALL_PACKAGES))

    def test_small_subset_uses_single_light_batch(self):
        batches = cells_release.plan_artifact_batches(["bytewise", "murmur3", "haskoin-store"])
        self.assertEqual(
            batches,
            [("rel-haskoin-store", ["haskoin-store"], 1), ("rel-libs", ["bytewise", "murmur3"], 2)],
        )

    def test_empty_list_returns_no_batches(self):
        self.assertEqual(cells_release.plan_artifact_batches([]), [])


class BuildAndSeedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_build_all_on_cells_dispatches_parallel_and_reuses_staged(self):
        stage = self.root / "stage"
        targets = [
            ("bytewise", "0.1.0", "a" * 40),
            ("haskoin-store", "4.0.0", "b" * 40),
        ]
        calls = []

        def fake_art(pkgs, out_dir, name=None, **_kw):
            calls.append(("art", name, list(pkgs)))
            for p in pkgs:
                ver = dict((t[0], t[1]) for t in targets)[p]
                (Path(out_dir) / f"{p}-{ver}.tar.gz").write_bytes(b"sdist")
                (Path(out_dir) / f"{p}-{ver}-docs.tar.gz").write_bytes(b"docs")
            return 0

        def fake_pkg(commit, version, out_dir, **_kw):
            calls.append(("pkg", commit, version))
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            (Path(out_dir) / "build.info").write_text(f"commit={commit}\nchannel=release\n")
            (Path(out_dir) / ".cells-checked").write_text(f"commit={commit}\n")
            return 0

        with (
            mock.patch.object(cells_release.cells_vm, "ensure_toolchain_vm"),
            mock.patch.object(cells_release.cells_vm, "workspace_tarball"),
            mock.patch.object(cells_release.cells_vm, "run_hackage_artifacts_vm", side_effect=fake_art),
            mock.patch.object(cells_release.cells_vm, "run_release_packages_vm", side_effect=fake_pkg),
        ):
            art_dir, pkg_dir = cells_release.build_all_on_cells(
                self.root, targets, stage, build_packages=True, again=False
            )
            self.assertEqual(len(calls), 3)
            self.assertTrue((art_dir / "bytewise-0.1.0.tar.gz").is_file())
            self.assertTrue((art_dir / "haskoin-store-4.0.0-docs.tar.gz").is_file())
            self.assertIsNotNone(pkg_dir)
            self.assertTrue((pkg_dir / ".cells-checked").is_file())

            # Second call without --again reuses everything and runs 0 Cells VMs
            calls.clear()
            cells_release.build_all_on_cells(self.root, targets, stage, build_packages=True, again=False)
            self.assertEqual(calls, [])

    def test_seed_store_packages_populates_haskell_release_work_dir(self):
        pkg_dir = self.root / "pkg"
        pkg_dir.mkdir()
        (pkg_dir / "build.info").write_text("commit=abcdef1234567890\n")
        (pkg_dir / ".cells-checked").write_text("commit=abcdef1234567890\n")
        state_home = self.root / "state"
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(state_home)}):
            cells_release.seed_store_packages(pkg_dir, "4.0.0", "abcdef1234567890")
        dest = state_home / "haskell-release" / "haskoin-store-4.0.0-abcdef123456" / "work" / "packages"
        self.assertTrue((dest / "build.info").is_file())
        self.assertTrue((dest / ".cells-checked").is_file())


if __name__ == "__main__":
    unittest.main()
