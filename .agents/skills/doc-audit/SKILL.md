---
name: doc-audit
description: Check the documentation of a Haskoin package (README, docs, changelog, comments) against its code for statements that are stale, false or contradictory, without changing anything. Use before a release, after a large change, or when asked to check the docs.
---
# Check the documentation against the code

You need the package, and a part to look at if not all of it. **Read only:** edit, commit and push nothing. Read
`AGENTS.md` first, and the package's own; the [feature](../feature/SKILL.md) skill says what documentation holds.

Look for:

- what the code no longer bears out: options, defaults, paths, commands, ports, versions;
- examples that would not compile or run;
- links to files or headings that do not exist;
- two documents that contradict each other;
- steps that name something removed.

Look in the code before you report a claim as false. Skip style.

Report one line for each finding: file and line, what it says, what is true, with the file and line in the code, and
whether you confirmed it or find it plausible. End with the count. None is a fine answer.
