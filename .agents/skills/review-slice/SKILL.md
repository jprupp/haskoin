---
name: review-slice
description: Review one slice of a change, a range of commits limited to some paths, for unintended behaviour changes, broken project rules, resource leaks, drifted bounds or pins, and documentation made false. Use on parts of a large change, one review for each. Not enough by itself for consensus, script or protocol code.
---
# Review one slice of a change

You need the repository, the range of commits and the paths. **Read only:** edit, commit and push nothing. Read
`AGENTS.md`, the package's own, and the rules of the [feature](../feature/SKILL.md), [run-tests](../run-tests/SKILL.md)
and package skills first. Use `git diff RANGE -- PATHS`, and read the code around each
change.

Look for, in this order:

1. behaviour that changed without being meant to;
2. breaks of a rule in any of those;
3. faults of concurrency and resources: leaks, unbounded growth, missing cleanup;
4. version bounds or pins that drifted;
5. documentation that the change made false.

Do not ask for tests of what the suite covers already, nor of what another library promises. Skip style.

Report one line for each finding: severity (high, medium, low), commit, file and line, what is wrong, and whether you
confirmed it or find it plausible. End with the count. None is a fine answer.
