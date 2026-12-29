#!/usr/bin/env python3
"""Warn before Stackage does.

    scripts/stackage_check.py                      the report of all our packages, on standard output
    scripts/stackage_check.py --out FILE NAME...   only these, the report into FILE, one line each on the terminal

It compares what Hackage has of our packages with the newest Stackage nightly, with Stackage's
build-constraints.yaml and with the open issues of Stackage. It changes nothing and exits with 1 if it finds a
problem. It needs Python 3, the network and, for the issues, a gh that is logged in.
"""
import argparse, datetime, json, os, re, subprocess, sys, urllib.request
from concurrent.futures import ThreadPoolExecutor

PACKAGES = ["haskoin-core", "secp256k1-haskell", "murmur3", "nqe",
            "statsd-rupp", "json-rpc", "rfc1751", "testbed", "warpy",
            "warpy-server", "haskoin-store"]
HACKAGE = "https://hackage.haskell.org"
STACKAGE = "https://www.stackage.org"
BC_URL = ("https://raw.githubusercontent.com/commercialhaskell/stackage/"
          "master/build-constraints.yaml")
REPO = "commercialhaskell/stackage"


def get(url, json_accept=False):
    req = urllib.request.Request(url, headers={
        "User-Agent": "stackage-check",
        **({"Accept": "application/json"} if json_accept else {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8", "replace")


def try_get(url, json_accept=False):
    try:
        return get(url, json_accept)
    except Exception as e:  # noqa: BLE001
        return None


# ---- versions and ranges ----
def vt(s):
    return tuple(int(x) for x in re.findall(r"\d+", s))


def cmp(a, b):
    n = max(len(a), len(b))
    a += (0,) * (n - len(a)); b += (0,) * (n - len(b))
    return (a > b) - (a < b)


TOK = re.compile(r"\s*(\|\||&&|\(|\)|\^>=|>=|<=|==|<|>|=|-any|-none|[0-9][0-9A-Za-z.*]*)")


def tokens(s):
    s = s.strip(); out = []; pos = 0
    while pos < len(s):
        m = TOK.match(s, pos)
        if not m:
            raise ValueError("bad range: " + s)
        out.append(m.group(1)); pos = m.end()
    return out


def parse_range(s):
    """Return predicate on version tuple. Empty = any."""
    toks = tokens(s)
    if not toks:
        return lambda v: True
    i = [0]

    def peek():
        return toks[i[0]] if i[0] < len(toks) else None

    def take():
        t = toks[i[0]]; i[0] += 1; return t

    def expr():
        l = conj()
        while peek() == "||":
            take(); r = conj(); l = (lambda a, b: lambda v: a(v) or b(v))(l, r)
        return l

    def conj():
        l = atom()
        while peek() == "&&":
            take(); r = atom(); l = (lambda a, b: lambda v: a(v) and b(v))(l, r)
        return l

    def atom():
        t = take()
        if t == "(":
            e = expr(); take(); return e
        if t == "-any":
            return lambda v: True
        if t == "-none":
            return lambda v: False
        op = t; ver = take()
        if op in ("==", "=") and ver.endswith(".*"):
            p = vt(ver)
            return lambda v: (v + (0,) * len(p))[:len(p)] == p
        w = vt(ver)
        if op in ("==", "="):
            return lambda v: cmp(v, w) == 0
        if op == ">=":
            return lambda v: cmp(v, w) >= 0
        if op == ">":
            return lambda v: cmp(v, w) > 0
        if op == "<=":
            return lambda v: cmp(v, w) <= 0
        if op == "<":
            return lambda v: cmp(v, w) < 0
        if op == "^>=":
            up = w[:max(1, min(len(w), 2))]
            up = up[:-1] + (up[-1] + 1,) if len(w) >= 2 else (w[0] + 1,)
            return lambda v: cmp(v, w) >= 0 and cmp(v, up) < 0
        raise ValueError("bad op " + op)

    return expr()


# ---- cabal file ----
def cabal_deps(text, own):
    """[(component, name, rangeText)] from every build-depends field."""
    lines = text.splitlines()
    comp = "?"; res = []; i = 0
    while i < len(lines):
        ln = lines[i]
        m = re.match(r"^(library|executable|test-suite|benchmark|foreign-library|common)\b\s*(.*)$", ln, re.I)
        if m:
            comp = (m.group(1).lower() + " " + m.group(2).strip()).strip()
        m = re.match(r"^(\s*)build-depends\s*:(.*)$", ln, re.I)
        if m:
            ind = len(m.group(1)); body = [m.group(2)]; j = i + 1
            while j < len(lines):
                l2 = lines[j]
                if l2.strip() and (len(l2) - len(l2.lstrip())) <= ind and not l2.lstrip().startswith("--"):
                    break
                body.append(l2); j += 1
            i = j
            txt = " ".join(re.sub(r"\s--\s.*$|^\s*--.*$", "", b) for b in body)
            for d in txt.split(","):
                d = d.strip()
                if not d:
                    continue
                mm = re.match(r"^([A-Za-z0-9_-]+)(?::(?:\{[^}]*\}|[\w-]+))?\s*(.*)$", d)
                if mm and mm.group(1) != own:
                    res.append((comp, mm.group(1), mm.group(2)))
            continue
        i += 1
    return res


# ---- build-constraints ----
def parse_bc(text):
    """Return (caps, skips): {pkg: [(section, line, issue)]}"""
    caps, skips = {}, {}
    section = None; sub = None; in_upper = False; comments = []
    issue_re = re.compile(r"(?:issues|pull)/(\d+)|#(\d+)")

    def issue(*srcs):
        nums = []
        for src in srcs:
            for m in issue_re.finditer(src):
                n = "#" + (m.group(1) or m.group(2))
                if n not in nums:
                    nums.append(n)
        return "/".join(nums) or "-"

    for raw in text.splitlines():
        if re.match(r"^[A-Za-z][\w-]*\s*:", raw):
            section = raw.split(":")[0]; in_upper = False; comments = []; continue
        if section == "packages":
            m = re.match(r'^    "([^"]+)"\s*:', raw)
            if m:
                in_upper = m.group(1) == "Stackage upper bounds"; comments = []; continue
            if "end of Stackage upper bounds" in raw:
                in_upper = False
            if not in_upper:
                continue
        elif section not in ("skipped-builds",) and not section.startswith(("expected-", "skipped-")):
            continue
        s = raw.strip()
        if not s:
            comments = []; continue
        if s.startswith("#"):
            comments.append(s); continue
        m = re.match(r"^-\s+([A-Za-z0-9_-]+)\s*(.*)$", s)
        if m:
            pkg, rest = m.group(1), m.group(2)
            trailing = rest.split("#", 1)[1] if "#" in rest else ""
            iss = issue(trailing, *comments)
            if section == "packages":
                if "<" in rest.split("#")[0]:
                    caps.setdefault(pkg, []).append(("Stackage upper bounds", s, iss))
            else:
                skips.setdefault(pkg, []).append((section, s, iss))
        comments = []
    return caps, skips


def gh_search(*args):
    try:
        r = subprocess.run(["gh", "search", "issues", "--repo", REPO, "--state", "open",
                            "--limit", "30", "--json", "number,title,url", *args],
                           capture_output=True, text=True, timeout=90)
        return json.loads(r.stdout) if r.returncode == 0 else None
    except Exception:  # noqa: BLE001
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", metavar="FILE", help="write the report here instead of standard output")
    ap.add_argument("packages", nargs="*")
    a = ap.parse_args()
    pkgs = a.packages or PACKAGES
    ours = set(PACKAGES)
    today = datetime.date.today().isoformat()

    snaps = json.loads(get(STACKAGE + "/snapshots", True))["snapshots"]
    nightly = next(e[0][0] for e in snaps if e[0][0].startswith("nightly-"))
    pool = ThreadPoolExecutor(12)
    f_cc = pool.submit(try_get, f"{STACKAGE}/{nightly}/cabal.config")
    f_bc = pool.submit(try_get, BC_URL)
    f_men = pool.submit(gh_search, "--mentions", "jprupp")
    f_pre = {p: pool.submit(try_get, f"{HACKAGE}/package/{p}/preferred", True) for p in pkgs}
    f_iss = {p: pool.submit(gh_search, p) for p in pkgs}
    cc = f_cc.result(); bc = f_bc.result()
    if cc is None or bc is None:
        sys.exit("stackage-check: cannot fetch nightly cabal.config or build-constraints.yaml")
    nver = {}
    for m in re.finditer(r"^\s*(?:constraints:)?\s*([A-Za-z0-9_-]+) (==(\S+?)|installed),?\s*$", cc, re.M):
        nver[m.group(1)] = m.group(3)  # None = GHC boot package ("installed")
    caps, skips = parse_bc(bc)

    hv = {}
    for p in pkgs:
        t = f_pre[p].result()
        try:
            hv[p] = json.loads(t)["normal-version"][0]
        except Exception:  # noqa: BLE001
            hv[p] = None
    f_cab = {p: pool.submit(try_get, f"{HACKAGE}/package/{p}-{hv[p]}/{p}.cabal") for p in pkgs if hv[p]}

    report = {}; total = 0
    for p in pkgs:
        probs, notes = [], []
        h = hv[p]
        if h is None:
            notes.append("not found on Hackage (or fetch failed)")
        if p not in nver:
            probs.append(f"missing from {nightly}")
        elif h and nver[p] and cmp(vt(h), vt(nver[p])) > 0:
            probs.append(f"Hackage {h} is newer than {nightly} ({nver[p]})")
        for sec, line, iss in caps.get(p, []):
            probs.append(f"cap in `{sec}`: `{line}` ({iss})")
        for sec, line, iss in skips.get(p, []):
            notes.append(f"skip in `{sec}`: `{line}` ({iss})")
        if h:
            cab = f_cab[p].result()
            if cab is None:
                notes.append(f"could not fetch {p}-{h}.cabal")
            else:
                seen = set()
                for comp, dep, rng in cabal_deps(cab, p):
                    # one line per dependency and range, whatever the component
                    key = (dep, rng)
                    if key in seen:
                        continue
                    seen.add(key)
                    if dep in ours:
                        # our own package lagging in the nightly is reported on its own line
                        if dep not in nver:
                            notes.append(f"{comp}: dependency `{dep}` is not in {nightly} (ours)")
                        continue
                    if dep not in nver:
                        probs.append(f"{comp}: dependency `{dep}` is not in {nightly}")
                    elif nver[dep] is None:
                        continue
                    else:
                        try:
                            ok = parse_range(rng)(vt(nver[dep]))
                        except Exception as e:  # noqa: BLE001
                            notes.append(f"{comp}: cannot parse `{dep} {rng}` ({e})"); continue
                        if not ok:
                            probs.append(f"{comp}: `{dep} {rng}` excludes nightly's {nver[dep]}")
        iss = f_iss[p].result()
        for i in iss or []:
            notes.append(f"open issue #{i['number']}: {i['title']} <{i['url']}>")
        if iss is None:
            notes.append("issue search failed")
        report[p] = (h, nver.get(p), probs, notes); total += len(probs)

    men = f_men.result()
    lines = [f"# Stackage check {today}", "",
             f"Snapshot: `{nightly}`. Problems: **{total}**.", "",
             "| package | Hackage | nightly | problems | notes |", "|---|---|---|---|---|"]
    for p, (h, n, pr, no) in report.items():
        state = n or ("installed" if p in nver else "missing")
        lines.append(f"| [{p}](#{p}) | {h or '?'} | {state} | {len(pr)} | {len(no)} |")
    for p, (h, n, pr, no) in report.items():
        lines += ["", f"## {p}", "", f"Hackage {h or '?'}, nightly {n or 'missing'}.", ""]
        lines += ["**Problems**", ""] + ([f"- {x}" for x in pr] or ["- none"])
        lines += ["", "**Notes**", ""] + ([f"- {x}" for x in no] or ["- none"])
    lines += ["", "## Open Stackage issues mentioning jprupp", ""]
    lines += [f"- #{i['number']}: {i['title']} <{i['url']}>" for i in men or []] or \
             ["- none" if men is not None else "- search failed"]
    text = "\n".join(lines) + "\n"
    if a.out:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        with open(a.out, "w") as fh:
            fh.write(text)
        for p, (h, n, pr, no) in report.items():
            print(f"{p}: Hackage {h or '?'}, nightly {n or ('installed' if p in nver else 'missing')}, "
                  f"{len(pr)} problems, {len(no)} notes")
        print(f"{total} problems; report: {a.out}")
    else:
        sys.stdout.write(text)
    sys.exit(1 if total else 0)


main()
