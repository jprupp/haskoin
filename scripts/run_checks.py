#!/usr/bin/env python3
"""Run the checks that a merge or a release of Haskoin needs, side by side, and keep their results.

    scripts/run_checks.py list merge             the checks of a merge: id, memory, cores, command
    scripts/run_checks.py run merge              run those that have not passed yet for the files as committed
    scripts/run_checks.py run release            the same for a release: Stack, Nix, virtual machines, benchmarks
    scripts/run_checks.py run release ID...      only these, and what they need, even if they passed before
    scripts/run_checks.py report release         the results so far, also while they run
    scripts/run_checks.py note ID TEXT           a remark that the report shows with a check

run takes --memory GB and --cores N, what all checks together may use. Without them it takes the memory that is
free when it starts and every processor. The memory of a check is an estimate to plan with, not a limit on it.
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
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# They follow other repositories and hold back no change (merge-feature skill).
APART = {"haskoin-indexer", "haskoin-wallet"}
BUILD_FOLDER = re.compile(r"^\?\? (.*/)?(\.stack-work[^/]*|dist-[^/]*|__pycache__)/$")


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


def test_check(p):
    return Check("test-" + p, "Test suites", "Every test of the package passes on the development build.", 3, 4,
                 "repos/" + p, "haskell-dev test", locks=("folder-" + p,))


def docs_check(p):
    return Check("docs-" + p, "Documentation", "The Haddock pages build with no broken markup and no comment problem.",
                 3, 3, "repos/" + p, "haskell-dev docs", after=("test-" + p,), locks=("folder-" + p,))


def merge_checks(top):
    """What every merge needs: all compiles together, every suite passes, the changed packages are documented."""
    ps, changed = packages(top), touched(top)
    return [
        Check("stack-build", "The whole project", "All packages, tests and benchmarks build from the one stack.yaml.",
              8, 8, ".", "stack build --test --no-run-tests --bench --no-run-benchmarks", locks=("stack",)),
        Check("test-scripts", "Test suites", "The scripts of this repository pass their own tests.", 1, 1, ".",
              "python3 -m unittest discover -s scripts/tests"),
        Check("test-tools", "Test suites", "The scripts that build and test the packages pass their own tests.", 2, 2,
              "repos/tools", "python3 -m unittest discover -s tests"),
        *[test_check(p) for p in ps],
        *[docs_check(p) for p in ps if p in changed],
    ]


def release_checks(top):
    """What a release needs besides: the release build, Nix, every way to install, the benchmarks."""
    store, ps = "repos/haskoin-store", packages(top)
    checks = [c for c in merge_checks(top) if c.group != "Documentation"] + [docs_check(p) for p in ps]

    def add(group, name, proves, memory, cores, command, folder=store, **more):
        checks.append(Check(name, group, proves, memory, cores, folder, command, **more))

    whole = "The whole project"
    add(whole, "nix-checks", "Every package builds with Nix and passes its suite there.", 12, 8,
        "nix flake check --print-build-logs --keep-going '.?submodules=1'", ".")
    add(whole, "pins", "Nix and Stack use the versions of nodes and libraries that the tests expect.", 3, 2,
        "scripts/release-tests pins")
    for p in ps:
        # They share the work folders of the packages they depend on: one at a time.
        add("Test suites on the release build", "release-" + p, "The tests pass with optimisation, as users run it.",
            8, 8, "haskell-dev test --stack --release", "repos/" + p, after=("stack-build",), locks=("stack",))
    deep = "Deep tests of haskoin-store"
    add(deep, "mirror-model", "The shared mempool equals the node's in every state of the larger model.", 6, 4,
        "scripts/release-tests mirror-model", after=("stack-build",), locks=("stack",))
    add(deep, "shuffled-listings", "Nothing relies on the order in which a file system lists a folder.", 4, 6,
        "scripts/release-tests shuffled-listings")
    add(deep, "suite-ubuntu", "The store builds with Stack on a fresh Ubuntu and passes its suite there.", 14, 8,
        'ci-local --vm --job os --apt "libsecp256k1-dev pkg-config zlib1g-dev" --docs .')

    machines = "Installing in fresh virtual machines"
    first = ("pod-ubuntu", "pod-fedora", "package-trixie")

    def machine(name, proves, command, memory=8, cores=4, locks=()):
        # The first machine of a distribution downloads its image: these three go before the others.
        add(machines, name, proves, memory, cores, "scripts/release-tests " + command,
            after=() if name in first else first, locks=locks)
    machine("pod-ubuntu", "The pod for one user: install, reboot, update and removal.", "pod-vm ubuntu")
    machine("pod-fedora", "The pod for the whole machine, with SELinux enforcing.", "pod-vm fedora")
    machine("install-ubuntu", "The one-line installer works with no login.", "pod-install-vm ubuntu")
    machine("install-tumbleweed", "The one-line installer brings Podman and the pod.", "pod-install-vm tumbleweed")
    for target in ("trixie", "resolute", "fedora45"):
        machine("package-" + target, "The packages install, upgrade, survive a reboot and are removed.",
                "package-vm " + target, locks=("package-vm",))
    machine("coreos", "On Fedora CoreOS the pod starts at the first boot.", "coreos-vm")
    machine("microos", "On openSUSE MicroOS the pod starts at the first boot.", "microos-vm")
    machine("pod-valkey", "Two stores share the Valkey of the machine.", "pod-valkey-vm")
    machine("outside", "The documented setup with an outside Valkey and node works as typed.", "outside-vm fedora", 10)
    machine("nixos", "The NixOS module runs node, Valkey and store.", "nixos-native", 6)
    for distro in ("fedora", "ubuntu", "debian"):
        machine("native-nix-" + distro, "The store from Nix runs without a container.",
                f"native-vm {distro} --nix --allow-compile", 10)
        machine("native-store-" + distro, "A program that Stack built on the same system runs without a container.",
                f"native-vm {distro} --store --cpus 8", 10, 8)

    containers = "Distribution packages in containers"
    add(containers, "packages-build", "The packages build for every target.", 4, 4, "packaging/check packages-build")
    add(containers, "packages-repo", "The signed repository is right.", 4, 4, "packaging/check packages-repo",
        needs=("packages-build",))
    for name, proves in (("publish", "Publishing works, against stand-ins."), ("hooks", "The release hooks work.")):
        add(containers, "packages-" + name, proves, 4, 4, "packaging/check packages-" + name, needs=("packages-repo",))
    listed = (top / store / "packaging/targets").read_text()
    for target in re.findall(r"^([a-z][a-z0-9]*)\s", listed, re.M):
        add(containers, "packages-install-" + target, "Add the repository, install, upgrade, remove and purge.", 3, 2,
            f'packaging/check "packages-install {target}"', needs=("packages-repo",))
    for name, proves in (("bench-import", "The speed of importing full blocks."),
                         ("bench-web", "The speed of the web API. Needs wrk, and REDIS_URL of a Valkey to use.")):
        add("Benchmarks", name, proves + " Compare with the last release.", 8, 4, "scripts/release-tests " + name,
            alone=True, measure=True)
    return checks


SETS = {"merge": merge_checks, "release": release_checks}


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


def free_memory():
    """The memory that programs can still take, in whole GB."""
    try:
        found = re.search(r"MemAvailable:\s+(\d+) kB", Path("/proc/meminfo").read_text())
    except FileNotFoundError:
        found = None
    if not found:
        raise Problem("cannot tell how much memory is free here: say it with --memory")
    return int(found[1]) // 2**20


def run(top, key, checks, results, memory, cores, say=print):
    """Run the checks in every order that their needs, locks and sizes allow. The ids that did not pass."""
    done = results.read("results.json")
    waiting, live, bad = list(checks), {}, []
    ids = {c.id for c in checks}

    def ready(c):
        ended = ids - {w.id for w in waiting} - {l.id for l, _ in live.values()}
        if any(x in ids and x not in ended for x in c.after + c.needs):
            return False
        if any(set(c.locks) & set(l.locks) for l, _ in live.values()):
            return False
        if c.alone or any(l.alone for l, _ in live.values()):
            return not live and not any(not w.alone for w in waiting)
        used_memory = sum(l.memory for l, _ in live.values())
        used_cores = sum(l.cores for l, _ in live.values())
        # One larger than all there is runs by itself, not never.
        return not live or used_memory + c.memory <= memory and used_cores + c.cores <= cores

    def start(c, pool):
        tries = done.setdefault(c.id, [])
        log = results.folder / "logs" / f"{c.id}.{len(tries) + 1}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "w") as out:
            # --norc: over SSH bash would read ~/.bashrc again, and the check would not have the PATH of this run.
            process = subprocess.Popen(["bash", "--norc", "-c", c.command], cwd=top / c.folder,
                                       stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                       start_new_session=True)
        live[pool.submit(process.wait)] = (c, process)
        tries.append({"status": "running", "began": time.time(), "log": str(log)})
        results.write("results.json", done)
        say(f"started  {c.id}")

    def end(c, code):
        this = done[c.id][-1]
        same = state(top) == key and not uncommitted(top, untracked=False)
        this["status"] = "failed" if code else "void" if not same else "measured" if c.measure else "passed"
        this["seconds"] = round(time.time() - this["began"])
        this["says"] = summary(Path(this["log"]).read_text(errors="replace"))
        results.write("results.json", done)
        say(f"{this['status']:8} {c.id}, {this['seconds']} s" + (f", {this['log']}" if code else ""))
        if this["status"] in ("failed", "void"):
            bad.append(c.id)

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(checks) or 1) as pool:
        try:
            while waiting or live:
                for c in list(waiting):
                    lost = [n for n in c.needs if n in bad]
                    if lost:
                        waiting.remove(c)
                        bad.append(c.id)
                        say(f"not run  {c.id}: it needs {', '.join(lost)}")
                    elif ready(c):
                        waiting.remove(c)
                        start(c, pool)
                if live:
                    for f in concurrent.futures.wait(live, return_when=concurrent.futures.FIRST_COMPLETED).done:
                        c, _ = live.pop(f)
                        end(c, f.result())
        finally:
            for _, process in live.values():
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
    return bad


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
            p.add_argument("--cores", type=int, metavar="N", default=os.cpu_count())
        if name == "report":
            p.add_argument("--format", choices=FORMATS, default="text")
            p.add_argument("--out", metavar="FILE")
    p = commands.add_parser("note")
    p.add_argument("id")
    p.add_argument("text")
    o = parser.parse_args(argv)
    top = workspace()
    key = state(top)
    results = Results(top, key)
    if o.do == "note":
        if o.id not in {c.id for c in release_checks(top)}:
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
    lacking = [x for x in ("haskell-dev", "stack", "nix") if not shutil.which(x)]
    if lacking:
        raise Problem("not on the PATH: " + ", ".join(lacking) + " (haskell-dev is in repos/tools)")
    results.claim()
    chosen = choose(checks, results, o.ids)
    memory = o.memory or free_memory()
    print(f"{len(chosen)} checks to run in {memory} GB and {o.cores} cores; logs in {results.folder}/logs")
    # A stop from outside ends the checks too.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    bad = run(top, key, chosen, results, memory, o.cores, say=lambda x: print(x, flush=True))
    print("without a pass: " + " ".join(bad) if bad else "all passed")
    return 1 if bad else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Problem as problem:
        sys.exit(f"run_checks: {problem}")
    except KeyboardInterrupt:
        sys.exit(130)
