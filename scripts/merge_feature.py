#!/usr/bin/env python3
"""Put a finished feature on master, as one commit in each repository that it touches.

    scripts/merge_feature.py plan BRANCH                 what would be merged, and what is missing
    scripts/merge_feature.py push BRANCH --messages DIR  squash, push, delete the branch, move the checkout to master
    scripts/merge_feature.py sync [DIR]                  bring a checkout and its packages forward to master

Run it in the checkout of jprupp/haskoin that has the branch. The branch has the same name here and in every package
that it touches. DIR of --messages has a commit message for each repository touched: haskoin.txt and NAME.txt.

What it guarantees:

  * A squashed commit has exactly the files of the tip of the branch, so what reaches master is what was tested.
    For this the branch must stand on master as it is on GitHub.
  * This repository names the squashed commit of each package touched, and the head of master of every other.
  * push refuses unless every check of `scripts/run_checks.py run merge` has passed for these very files.
  * A squashed commit is signed, as git is set to sign. Without a key that signs, nothing is pushed.
  * No push is forced, and this repository goes last, so that it never names a commit that GitHub lacks. All pushes
    are tried without effect first. One that stopped half way is run again, and goes on from there.
  * A branch is deleted only where all its commits were merged.

haskoin-indexer and haskoin-wallet are merged apart: the commit named here need only be on their own master.
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import run_checks as checks
from run_checks import APART, Problem, git, git_or_none, tree

MASTER = "refs/remotes/origin/master"


def commit(repo, ref):
    return git_or_none(repo, "rev-parse", "-q", "--verify", ref + "^{commit}")


def ancestor(repo, old, new):
    return git_or_none(repo, "merge-base", "--is-ancestor", old, new) is not None


def fetch(repos):
    """Fetch every repository, all at once."""
    started = [(r, subprocess.Popen(["git", "-C", str(r), "fetch", "-q", "--prune", "origin"])) for r in repos]
    failed = [str(r) for r, p in started if p.wait()]
    if failed:
        raise Problem("could not fetch: " + ", ".join(failed))


class Feature:
    """A branch, in the workspace and in the packages it touches."""

    def __init__(self, top, branch):
        self.top, self.branch, self.problems = top, branch, []
        self.tip = commit(top, "refs/heads/" + branch)
        if branch == "master" or not self.tip:
            raise Problem(f"no feature branch {branch} in {top}")
        self.links = checks.gitlinks(top, self.tip)
        absent = [n for n in self.links if not (self.repo(n) / ".git").exists()]
        if absent:
            raise Problem("packages not here: " + ", ".join(absent))
        fetch([top] + [self.repo(n) for n in self.links])
        self.touched = {}  # package: the tip of its branch
        for name, link in self.links.items():
            self.look(name, link)
        self.look_here()

    def repo(self, name):
        return self.top / "repos" / name

    def merged(self, name):
        """Whether master has the files of the branch already, after a push that stopped half way."""
        return tree(self.repo(name), MASTER) == tree(self.repo(name), self.touched[name])

    def look(self, name, link):
        repo = self.repo(name)
        tip = commit(repo, "refs/heads/" + self.branch)
        if not commit(repo, link):
            self.problems.append(f"{name}: {link[:9]}, which haskoin names, is not in this checkout")
        elif name in APART:
            if not ancestor(repo, link, MASTER):
                self.problems.append(f"{name}: {link[:9]} is not on its master on GitHub; merge it there first")
        elif tip and not ancestor(repo, tip, MASTER):
            self.touched[name] = tip
            if tip != link:
                self.problems.append(f"{name}: haskoin names {link[:9]}, but the branch is at {tip[:9]}")
            if not ancestor(repo, MASTER, tip) and not self.merged(name):
                self.problems.append(f"{name}: master has moved; rebase the branch on origin/master")
        elif link != commit(repo, MASTER):
            self.problems.append(f"{name}: the branch does not touch it, but {link[:9]} is not the head of its master")

    def look_here(self):
        if git_or_none(self.top, "symbolic-ref", "-q", "--short", "HEAD") != self.branch:
            self.problems.append(f"haskoin: {self.branch} is not checked out in {self.top}")
        elif not ancestor(self.top, MASTER, self.tip):
            landed = {n: commit(self.repo(n), MASTER) for n in self.touched if self.merged(n)}
            if len(landed) < len(self.touched) or self.tree_with(landed) != tree(self.top, MASTER):
                self.problems.append("haskoin: master has moved; rebase the branch on origin/master")
        elif tree(self.top, self.tip) == tree(self.top, MASTER):
            self.problems.append("haskoin: the branch changes nothing")
        self.problems += checks.uncommitted(self.top)

    def tree_with(self, new):
        """The files of the branch here, naming these commits of packages in place of its own."""
        with tempfile.TemporaryDirectory() as folder:
            env = {"GIT_INDEX_FILE": os.path.join(folder, "index")}
            git(self.top, "read-tree", self.tip, env=env)
            for name, sha in new.items():
                git(self.top, "update-index", "--cacheinfo", f"160000,{sha},repos/{name}", env=env)
            return git(self.top, "write-tree", env=env)

    def push_address(self, repo):
        """Where to push. .gitmodules has HTTPS for everyone; who pushes this repository over SSH does so for all."""
        here, own = (git(r, "remote", "get-url", "--push", "origin") for r in (self.top, repo))
        ssh = re.match(r"(ssh://git@github\.com/|git@github\.com:)", here)
        return own.replace("https://github.com/", ssh[1], 1) if ssh else own

    def missing(self):
        """The checks that have not passed for the files of the branch."""
        return checks.Results(self.top, checks.state(self.top)).missing(checks.merge_checks(self.top))


def plan(f):
    for name, repo, tip in [*((n, f.repo(n), t) for n, t in f.touched.items()), ("haskoin", f.top, f.tip)]:
        print(f"{name}: {git(repo, 'rev-list', '--count', f'{MASTER}..{tip}')} commits become one")
    print("messages: " + " ".join(f"{n}.txt" for n in [*f.touched, "haskoin"]))
    for problem in f.problems:
        print("problem: " + problem)
    missing = [] if f.problems else f.missing()
    if missing:
        print("checks without a pass: " + " ".join(c.id for c in missing))
        print("run them with: scripts/run_checks.py run merge")
    elif not f.problems:
        print("ready to push")
    return 1 if f.problems or missing else 0


def message(folder, name):
    path = Path(folder) / (name + ".txt")
    text = path.read_text().strip() if path.exists() else ""
    if not text:
        raise Problem(f"no commit message in {path}")
    return text + "\n"


def push(f, folder):
    if f.problems:
        raise Problem("not ready:\n  " + "\n  ".join(f.problems))
    missing = f.missing()
    if missing:
        raise Problem("checks without a pass (scripts/run_checks.py run merge): " + " ".join(c.id for c in missing))
    messages = {n: message(folder, n) for n in [*f.touched, "haskoin"]}
    new, to_push = {}, []

    def squash(name, repo, files):
        if files == tree(repo, MASTER):
            new[name] = commit(repo, MASTER)
            print(f"{name}: already on master")
        else:
            # commit-tree takes no notice of commit.gpgsign: -S is what signs.
            new[name] = git(repo, "commit-tree", "-S", files, "-p", MASTER, "-F", "-", stdin=messages[name])
            to_push.append((name, repo))

    for name, tip in f.touched.items():
        squash(name, f.repo(name), tree(f.repo(name), tip))
    squash("haskoin", f.top, f.tree_with(new))
    for trial in (["--dry-run"], []):
        for name, repo in to_push:
            git(repo, "push", "-q", *trial, f.push_address(repo), f"{new[name]}:refs/heads/master")
            if not trial:
                git(repo, "update-ref", MASTER, new[name])
                print(f"{name}: pushed {new[name][:9]}")
    left = []
    for name, repo, tip in [*((n, f.repo(n), t) for n, t in f.touched.items()), ("haskoin", f.top, f.tip)]:
        left += delete_branch(name, repo, f.branch, tip, f.push_address(repo))
    left += sync(f.top, {f.tip, *f.touched.values()})
    return finish(left)


def delete_branch(name, repo, branch, tip, address):
    """Delete the merged branch, on GitHub and here. What is left for a person to do."""
    left = []
    there = git(repo, "ls-remote", address, "refs/heads/" + branch).split()
    if there and commit(repo, there[0]) and ancestor(repo, there[0], tip):
        git(repo, "push", "-q", address, "--delete", "refs/heads/" + branch)
    elif there:
        left.append(f"{name}: {branch} on GitHub has commits that were not merged, so it stays")
    if git_or_none(repo, "symbolic-ref", "-q", "--short", "HEAD") == branch:
        git(repo, "checkout", "-q", "--detach")
    if git_or_none(repo, "branch", "-q", "-D", branch) is None:
        left.append(f"{name}: {branch} stays here, as another worktree has it checked out")
    return left


def forward(name, repo, to, merged):
    """Move a checkout to a commit of master, never over work. What is left for a person to do."""
    if git(repo, "status", "--porcelain", "--ignore-submodules=all", "--untracked-files=no"):
        return [f"{name}: not moved, as {repo} has changes"]
    branch = git_or_none(repo, "symbolic-ref", "-q", "--short", "HEAD")
    if branch not in (None, "master"):
        return [f"{name}: not moved, as {repo} is on {branch}"]
    head = commit(repo, "HEAD")
    if branch is None and head not in merged and not ancestor(repo, head, MASTER):
        return [f"{name}: not moved, as {repo} is at {head[:9]}, which is not on master"]
    # Another worktree may have master: this one is then at its commit, without a branch.
    if branch is None and (not ancestor(repo, "refs/heads/master", to)
                           or git_or_none(repo, "checkout", "-q", "master") is None):
        git(repo, "checkout", "-q", "--detach", to)
    elif git_or_none(repo, "merge", "-q", "--ff-only", to) is None:
        return [f"{name}: not moved, as master in {repo} has other commits, or a file is in the way"]
    return []


def sync(top, merged=frozenset()):
    """Bring this checkout and its packages to master as fetched."""
    left = forward("haskoin", top, commit(top, MASTER), merged)
    if left:
        return left
    for name, link in checks.gitlinks(top, "HEAD").items():
        repo = top / "repos" / name
        if (repo / ".git").exists() and commit(repo, "HEAD") != link:
            left += forward(name, repo, link, merged)
    return left


def finish(left):
    for x in left:
        print("left to do: " + x)
    if not left:
        print("this checkout is at master, and nothing is left to do")
    return 1 if left else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="do", required=True)
    for name in ("plan", "push"):
        p = commands.add_parser(name)
        p.add_argument("branch")
        if name == "push":
            p.add_argument("--messages", required=True, metavar="DIR")
    commands.add_parser("sync").add_argument("folder", nargs="?", default=".")
    o = parser.parse_args(argv)
    if o.do == "sync":
        top = checks.workspace(o.folder)
        fetch([top] + [r for n in checks.gitlinks(top, "HEAD") if ((r := top / "repos" / n) / ".git").exists()])
        return finish(sync(top))
    f = Feature(checks.workspace(), o.branch)
    return plan(f) if o.do == "plan" else push(f, o.messages)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Problem as problem:
        sys.exit(f"merge_feature: {problem}")
