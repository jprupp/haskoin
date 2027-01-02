"""Tests of run_checks.py and merge_feature.py, on small repositories made for each test, with no network."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import merge_feature as mf  # noqa: E402
import run_checks as rc  # noqa: E402
from run_checks import Check, Problem, Results, git  # noqa: E402

# Git without the settings of the machine, with submodules from folders, and signing with the key of the test.
GIT = {
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_CONFIG_COUNT": "4",
    "GIT_CONFIG_KEY_0": "protocol.file.allow", "GIT_CONFIG_VALUE_0": "always",
    "GIT_CONFIG_KEY_1": "init.defaultBranch", "GIT_CONFIG_VALUE_1": "master",
    "GIT_CONFIG_KEY_2": "gpg.format", "GIT_CONFIG_VALUE_2": "ssh",
    "GIT_CONFIG_KEY_3": "user.signingkey",
    "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.com",
}


def check(name, command="true", **more):
    return Check(name, "Group", "It works.", more.pop("memory", 1), more.pop("cores", 1), ".", command, **more)


class Workspace(unittest.TestCase):
    """haskoin with the packages a, b and haskoin-wallet; feat changes a and haskoin."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        key = str(self.root / "signing-key")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
        patch = mock.patch.dict(os.environ, {
            **GIT, "GIT_CONFIG_VALUE_3": key,
            "HASKOIN_SLOTS_DIR": str(self.root / "slots"),
            "HASKOIN_NO_SYSTEMD": "1",
            "HASKOIN_NO_MEM_GATE": "1",
        })
        patch.start()
        self.addCleanup(patch.stop)
        for name in ("a", "b", "haskoin-wallet", "haskoin"):
            git(self.root, "init", "-q", "--bare", f"{name}.git")
            git(self.root, "clone", "-q", f"{name}.git", f"seed-{name}")
            seed = self.root / f"seed-{name}"
            if name == "haskoin":
                (seed / "stack.yaml").write_text("packages:\n  - repos/a\n  - repos/b\n")
                for package in ("a", "b", "haskoin-wallet"):
                    git(seed, "submodule", "add", "-q", f"{self.root}/{package}.git", f"repos/{package}")
            self.commit(seed, "file", "one\n")
            git(seed, "push", "-q", "origin", "master")
        git(self.root, "clone", "-q", "--recurse-submodules", "haskoin.git", "work")
        self.top = self.root / "work"
        self.a, self.b = self.top / "repos/a", self.top / "repos/b"
        for repo in (self.top, self.a):
            git(repo, "checkout", "-q", "-b", "feat")
        self.commit(self.a, "file", "two\n")
        self.commit(self.a, "file", "three\n")
        self.commit(self.top, "file", "two\n")
        self.messages = self.root / "messages"
        self.messages.mkdir()
        for name in ("a", "haskoin"):
            (self.messages / f"{name}.txt").write_text(f"The feature in {name}\n")

    def commit(self, repo, name, text):
        (repo / name).write_text(text)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"{name} is {text.strip()}")

    def elsewhere(self, name):
        """Someone else pushes to master."""
        self.commit(self.root / f"seed-{name}", "other", "new\n")
        git(self.root / f"seed-{name}", "push", "-q", "origin", "master")

    def pass_all(self):
        results = Results(self.top, rc.state(self.top))
        done = {c.id: [{"status": "passed"}] for c in rc.merge_checks(self.top)}
        results.write("results.json", done)

    def github(self, name, ref="master"):
        return rc.git_or_none(self.root / f"{name}.git", "rev-parse", "-q", "--verify", ref)

    def push(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = mf.push(mf.Feature(self.top, "feat"), self.messages)
        return code, out.getvalue()

    def problems(self):
        return "\n".join(mf.Feature(self.top, "feat").problems)


class Merge(Workspace):
    def test_merges_one_commit_in_each_repository(self):
        for repo in (self.a, self.top):
            git(repo, "push", "-q", "origin", "feat")
        self.pass_all()
        old, files = self.github("a"), rc.tree(self.a, "feat")
        code, out = self.push()
        self.assertEqual((code, out.count("pushed")), (0, 2), out)
        self.assertEqual(self.github("a", "master^"), old)
        self.assertEqual(self.github("a", "master^{tree}"), files)
        self.assertEqual(rc.gitlinks(self.root / "haskoin.git", "master")["a"], self.github("a"))
        self.assertEqual(git(self.root / "haskoin.git", "log", "-1", "--format=%s", "master"),
                         "The feature in haskoin")
        for name in ("a", "haskoin"):
            self.assertIn("\ngpgsig ", git(self.root / f"{name}.git", "cat-file", "commit", "master"))
        for name, repo in (("a", self.a), ("haskoin", self.top)):
            self.assertIsNone(self.github(name, "feat"))
            self.assertEqual(git(repo, "symbolic-ref", "--short", "HEAD"), "master")
            self.assertEqual(git(repo, "rev-parse", "HEAD"), self.github(name))
        self.assertEqual(rc.uncommitted(self.top), [])

    def test_results_hold_for_the_squashed_commit(self):
        self.pass_all()
        self.push()
        self.assertEqual(Results(self.top, rc.state(self.top)).missing(rc.merge_checks(self.top)), [])

    def test_refuses_without_the_checks(self):
        with self.assertRaisesRegex(Problem, "without a pass.*stack-build.*docs-a"):
            self.push()
        self.pass_all()
        self.commit(self.top, "file", "four\n")
        with self.assertRaisesRegex(Problem, "without a pass"):
            self.push()

    def test_refuses_a_missing_message_before_it_pushes(self):
        self.pass_all()
        (self.messages / "haskoin.txt").write_text(" \n")
        old = self.github("a")
        with self.assertRaisesRegex(Problem, "haskoin.txt"):
            self.push()
        self.assertEqual(self.github("a"), old)

    def test_pushes_nothing_without_a_signature(self):
        self.pass_all()
        old = self.github("a")
        os.environ["GIT_CONFIG_VALUE_3"] = str(self.root / "no-such-key")
        with self.assertRaisesRegex(Problem, "commit-tree"):
            self.push()
        self.assertEqual(self.github("a"), old)

    def test_goes_on_after_a_push_that_stopped_half_way(self):
        self.pass_all()
        hook = self.root / "haskoin.git/hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        with self.assertRaisesRegex(Problem, "push"):
            self.push()
        landed = self.github("a")
        hook.unlink()
        code, out = self.push()
        self.assertEqual((code, self.github("a")), (0, landed), out)
        self.assertIn("a: already on master", out)
        self.assertEqual(rc.gitlinks(self.root / "haskoin.git", "master")["a"], landed)

    def test_names_what_is_not_ready(self):
        self.assertEqual(self.problems(), "")
        self.commit(self.a, "file", "four\n")
        self.assertIn("a: haskoin names", self.problems())
        (self.b / "file").write_text("changed\n")
        self.assertIn("b: not committed", self.problems())

    def test_wants_the_branch_on_the_newest_master(self):
        self.elsewhere("haskoin")
        self.elsewhere("a")
        self.elsewhere("b")
        found = self.problems()
        self.assertIn("haskoin: master has moved", found)
        self.assertIn("a: master has moved", found)
        self.assertIn("b: the branch does not touch it", found)

    def test_the_wallet_holds_nothing_back(self):
        self.elsewhere("haskoin-wallet")
        self.assertEqual(self.problems(), "")

    def test_keeps_a_branch_with_commits_of_others(self):
        self.pass_all()
        seed = self.root / "seed-a"
        self.commit(seed, "other", "theirs\n")
        git(seed, "push", "-q", "origin", "HEAD:feat")
        code, out = self.push()
        self.assertEqual(code, 1)
        self.assertIn("not merged, so it stays", out)
        self.assertIsNotNone(self.github("a", "feat"))

    def test_sync_leaves_work_alone(self):
        other = self.root / "other"
        git(self.root, "clone", "-q", "--recurse-submodules", "haskoin.git", "other")
        self.pass_all()
        self.push()
        (other / "file").write_text("work\n")
        git(other, "fetch", "-q")
        self.assertIn("has changes", mf.sync(other)[0])
        git(other, "checkout", "-q", "file")
        mf.fetch([other / "repos/a"])
        self.assertEqual(mf.sync(other), [])
        self.assertEqual(rc.uncommitted(other), [])

    def test_packages_follow_to_ssh(self):
        f = mf.Feature(self.top, "feat")
        git(self.a, "remote", "set-url", "origin", "https://github.com/jprupp/a.git")
        self.assertEqual(f.push_address(self.a), "https://github.com/jprupp/a.git")
        git(self.top, "remote", "set-url", "origin", "git@github.com:jprupp/haskoin.git")
        self.assertEqual(f.push_address(self.a), "git@github.com:jprupp/a.git")


class Checks(Workspace):
    def go(self, checks, memory=8, cores=8):
        key = rc.state(self.top)
        results = Results(self.top, key)
        lines = []
        bad = rc.run(self.top, key, checks, results, memory, cores, say=lines.append)
        return bad, results, lines

    def order(self, lines):
        """started and ended, in the order they happened."""
        return [("+" if x.startswith("started") else "-") + x[9:].split(",")[0] for x in lines]

    def test_documents_and_skills_do_not_change_the_state(self):
        old = rc.state(self.top)
        (self.top / ".agents").mkdir()
        self.commit(self.top, ".agents/x", "x")
        self.commit(self.top, "README.md", "x")
        self.assertEqual(rc.state(self.top), old)
        self.commit(self.top, "flake.nix", "x")
        self.assertNotEqual(rc.state(self.top), old)

    def test_only_changed_packages_need_documentation(self):
        self.assertEqual([c.id for c in rc.merge_checks(self.top) if c.id.startswith("docs-")], ["docs-a"])

    def test_independent_checks_run_together(self):
        # Each waits for the other through a pair of pipes: one after the other, they would never end.
        for name in "xy":
            os.mkfifo(self.root / name)
        a = check("a", f"echo hi > {self.root}/x; read l < {self.root}/y")
        b = check("b", f"read l < {self.root}/x; echo hi > {self.root}/y")
        self.assertEqual(self.go([a, b])[0], [])

    def test_order_and_locks_and_sizes(self):
        cases = {
            "after": [check("b", after=("a",)), check("a", "false")],
            "needs": [check("b", needs=("a",)), check("a")],
            "alone": [check("b", alone=True), check("a")],
        }
        for name, checks in cases.items():
            with self.subTest(name):
                self.assertEqual(self.order(self.go(checks)[2]), ["+a", "-a", "+b", "-b"])
        cases = {
            "locks": [check("a", locks=("l",)), check("b", locks=("l",))],
            "memory": [check("a", memory=5), check("b", memory=5)],
            "larger than all": [check("a", memory=50), check("b", cores=50)],
        }
        for name, checks in cases.items():
            with self.subTest(name):
                self.assertEqual(self.order(self.go(checks)[2]), ["+a", "-a", "+b", "-b"])

    def test_what_needs_a_failure_does_not_run(self):
        bad, results, _ = self.go([check("a", "exit 3"), check("b", needs=("a",)), check("c", needs=("b",))])
        self.assertEqual(bad, ["a", "b", "c"])
        self.assertEqual(results.status(check("b")), "waiting")

    def test_a_pass_does_not_count_if_the_files_changed(self):
        bad, results, _ = self.go([check("a", "echo x >> repos/b/file")])
        self.assertEqual((bad, results.status(check("a"))), (["a"], "void"))

    def test_choose(self):
        a, b, c = checks = [check("a"), check("b", needs=("a",)), check("c")]
        results = Results(self.top, "k")
        self.assertEqual(rc.choose(checks, results, ["b"]), [a, b])
        results.write("results.json", {"a": [{"status": "passed"}]})
        self.assertEqual(rc.choose(checks, results, ["b"]), [b])
        self.assertEqual(rc.choose(checks, results, []), [b, c])
        self.assertEqual(rc.choose(checks, results, ["a"]), [a])
        with self.assertRaises(Problem):
            rc.choose(checks, results, ["z"])

    def test_one_run_at_a_time(self):
        first, second = Results(self.top, "k"), Results(self.top, "k")
        first.write("results.json", {"a": [{"status": "running"}]})
        self.assertEqual(second.status(check("a")), "stopped")
        first.claim()
        self.assertEqual(second.status(check("a")), "running")
        with self.assertRaises(Problem):
            second.claim()
        first.lock.close()

    def test_an_interrupted_run_ends_its_checks(self):
        os.mkfifo(self.root / "ready")

        def say(line):
            # The check has begun: stop here, as a signal would.
            with open(self.root / "ready") as f:
                self.pid = int(f.read())
            raise KeyboardInterrupt
        c = check("a", f"echo $$ > {self.root}/ready; read forever < {self.root}/never")
        os.mkfifo(self.root / "never")
        with self.assertRaises(KeyboardInterrupt):
            rc.run(self.top, "k", [c], Results(self.top, "k"), 8, 8, say=say)
        # run has waited for the process, so it is gone.
        with self.assertRaises(ProcessLookupError):
            os.kill(self.pid, 0)

    def test_host_budget_shares_slots_and_caps_categories(self):
        budget = rc.HostBudget(self.root / "host-slots")
        s1, err = budget.try_claim("vm1", 7, 4, "vm", False, 20, 16, max_vms=2, max_nix=1)
        self.assertIsNotNone(s1, err)
        s2, err = budget.try_claim("vm2", 7, 4, "vm", False, 20, 16, max_vms=2, max_nix=1)
        self.assertIsNotNone(s2, err)
        s3, reason = budget.try_claim("vm3", 4, 4, "vm", False, 20, 16, max_vms=2, max_nix=1)
        self.assertIsNone(s3)
        self.assertIn("VM cap", reason)
        # Releasing s1 frees both memory and a VM slot; exclusive checks wait until all slots clear.
        budget.release(s1)
        alone, reason = budget.try_claim("bench", 8, 4, "other", True, 20, 16)
        self.assertIsNone(alone)
        self.assertIn("waiting", reason)
        budget.release(s2)
        alone, err = budget.try_claim("bench", 8, 4, "other", True, 20, 16)
        self.assertIsNotNone(alone, err)
        budget.release(alone)

    def test_adapt_for_cells_routes_all_checks_to_vms(self):
        top = rc.workspace(Path(__file__).parent)
        with mock.patch.object(rc, "touched", return_value=[]):
            raw = rc.release_checks(top)
        adapted = rc.adapt_for_cells(raw)
        self.assertEqual(len(adapted), len(raw))
        by_id = {c.id: c for c in adapted}
        for c in adapted:
            self.assertIn("HASKOIN_VM_BACKEND=cells", c.env)
            self.assertEqual(c.kind, "other")
            self.assertEqual((c.memory, c.cores), (1, 1))
            if c.group != "Installing in fresh virtual machines":
                self.assertTrue(c.command.startswith("python3 scripts/cells_vm.py "), f"{c.id}: {c.command}")
        self.assertNotIn("stack-build", by_id)
        self.assertNotIn("suite-ubuntu", by_id)
        self.assertNotIn("native-nix-debian", by_id)
        self.assertNotIn("native-store-fedora", by_id)
        self.assertIn("nix-checks", by_id["nixos"].needs)
        self.assertIn("nix-checks", by_id["native-nix-fedora"].needs)
        self.assertIn("nix-checks", by_id["native-nix-ubuntu"].needs)
        for cid in ("pod-user-ubuntu", "pod-system-fedora", "pod-valkey-ubuntu", "pod-smoke-debian",
                    "package-forky", "package-resolute", "package-fedora45", "outside", "coreos"):
            self.assertIn(cid, by_id)
            self.assertIn("nix-checks", by_id[cid].needs)
        for cid in ("mirror-model", "shuffled-listings", "bench-import", "bench-web"):
            self.assertIn(cid, by_id)
        self.assertIn("packages-install forky", by_id["packages-install-forky"].command)
        self.assertIn("nix-checks", by_id["nix-checks"].command)
        # pack_batches collapses fast, docs, packaging, and bench checks into 5 batch VMs while preserving deps.
        packed = rc.pack_batches(adapted)
        pby = {c.id: c for c in packed}
        for b in ("batch-fast", "batch-docs", "batch-pkg-a", "batch-pkg-b", "batch-bench"):
            self.assertIn(b, pby)
        self.assertEqual(len(pby["batch-fast"].members), 3)
        self.assertEqual(len(pby["batch-docs"].members), 12)
        self.assertEqual(len(pby["batch-pkg-a"].members), 4)
        self.assertEqual(len(pby["batch-pkg-b"].members), 4)
        self.assertEqual(len(pby["batch-bench"].members), 2)
        self.assertEqual(pby["batch-fast"].after, ())
        self.assertEqual(pby["batch-fast"].batch_network, "internet")
        self.assertEqual(pby["batch-docs"].after, ())
        self.assertEqual(pby["batch-pkg-a"].needs, ("packages-repo",))
        self.assertEqual(len(packed), len(adapted) - 25 + 5)
        # Single-item selection stays unbatched.
        single = rc.pack_batches([by_id["test-scripts"]])
        self.assertEqual([c.id for c in single], ["test-scripts"])

    def test_reports_say_the_same_in_every_format(self):
        checks = [check("good", "echo '3 examples, 0 failures'"), check("bad<", "exit 1")]
        self.go(checks)
        results = self.go(checks)[1]
        results.write("notes.json", {"bad<": "A known | cause"})
        found = rc.rows(checks, results)
        text = {n: f("Title", "About.", found) for n, f in rc.FORMATS.items()}
        for name, x in text.items():
            with self.subTest(name):
                self.assertIn("1 of 2 checks done, 1 without a pass", x)
                self.assertIn("3 examples, 0 failures", x)
                self.assertIn("Failed 1 time(s) before", x)
        self.assertIn("known \\| cause", text["markdown"])
        self.assertIn("bad&lt;", text["html"])
        self.assertNotIn("bad<", text["html"])
        self.assertEqual(json.loads(text["json"])["checks"][0]["status"], "passed")


class CommandLine(Workspace):
    """The two programs as a person types them, with stand-ins for the tools that build and test."""

    def setUp(self):
        super().setUp()
        tools = self.root / "tools"
        tools.mkdir()
        for name in ("haskell-dev", "stack", "nix"):
            (tools / name).write_text("#!/bin/sh\necho '3 examples, 0 failures'\n")
            (tools / name).chmod(0o755)
        # As over SSH, where bash may read ~/.bashrc for a command: a PATH set there must not hide the stand-ins.
        (self.root / ".bashrc").write_text("PATH=/nowhere\n")
        self.env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "HOME": str(self.root),
                    "SSH_CLIENT": "stand-in", "SHLVL": "0"}
        self.env.pop("NIX_CONFIG", None)

    def script(self, name, *args):
        r = subprocess.run([sys.executable, str(Path(rc.__file__).with_name(name)), *args], cwd=self.a, env=self.env,
                           capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def test_hold_runs_under_host_budget_and_sets_nix_config(self):
        code, out = self.script("run_checks.py", "hold", "--name", "pub", "--memory", "4", "--cores", "4",
                                "--kind", "nix", "--env", "FOO=bar", "--", "sh", "-c",
                                'printf "%s|%s|%s" "$HASKOIN_HOLD_ACTIVE" "$FOO" "$NIX_CONFIG"')
        self.assertEqual(code, 0, out)
        self.assertIn("1|bar|max-jobs = 2", out)
        self.assertIn("cores = 4", out)

    def test_run_and_report(self):
        run = ("run", "merge", "--local", "--memory", "8", "test-a", "docs-a", "stack-build")
        code, out = self.script("run_checks.py", *run)
        self.assertEqual((code, out.count("passed  ")), (0, 3), out)
        # note knows the checks of a release too, and those read this file of haskoin-store.
        targets = self.top / "repos/haskoin-store/packaging/targets"
        targets.parent.mkdir(parents=True)
        targets.write_text("forky debian\n")
        self.assertEqual(self.script("run_checks.py", "note", "test-a", "Seen by a person"), (0, ""))
        shutil.rmtree(self.top / "repos/haskoin-store")
        out = self.script("run_checks.py", "report", "merge")[1]
        self.assertRegex(out, r"passed +test-a .*3 examples, 0 failures\. Seen by a person")
        code, out = self.script("merge_feature.py", "plan", "feat")
        self.assertEqual(code, 1)
        self.assertRegex(out, "checks without a pass: .*test-b")
        self.assertNotIn("test-a", out)
        (self.b / "file").write_text("changed\n")
        code, out = self.script("run_checks.py", *run)
        self.assertEqual(code, 1)
        self.assertIn("b: not committed", out)


class Catalogue(unittest.TestCase):
    """The checks of this checkout, which must have its packages."""

    def test_every_check_can_start(self):
        top = rc.workspace(Path(__file__).parent)
        with mock.patch.object(rc, "touched", return_value=["haskoin-core"]):
            checks = rc.release_checks(top)
        ids = [c.id for c in checks]
        self.assertEqual(len(ids), len(set(ids)))
        ended = set()
        while len(ended) < len(ids):
            now = {c.id for c in checks if set(c.after + c.needs) <= ended} - ended
            self.assertTrue(now, "these wait for each other, or for a check that does not exist")
            ended |= now
        for c in checks:
            self.assertTrue((top / c.folder).is_dir(), c.folder)
            script = c.command.split()[0]
            if "/" in script:
                self.assertTrue(os.access(top / c.folder / script, os.X_OK), script)

    def test_it_has_the_release_tests_of_the_store(self):
        top = rc.workspace(Path(__file__).parent)
        with mock.patch.object(rc, "touched", return_value=[]):
            commands = {c.command for c in rc.release_checks(top)}
        listed = subprocess.run(["scripts/release-tests", "all", "--list"], cwd=top / "repos/haskoin-store",
                                capture_output=True, text=True, check=True).stdout
        ours = {x.removeprefix("scripts/release-tests ").split()[0] for x in commands if "release-tests" in x}
        theirs = {x.removeprefix("scripts/release-tests ").split()[0] for x in listed.splitlines() if x.strip()}
        self.assertEqual(theirs - ours, set())


if __name__ == "__main__":
    unittest.main()
