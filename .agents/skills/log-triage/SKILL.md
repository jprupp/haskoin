---
name: log-triage
description: Read the log of a failed test, build or virtual machine run and report the first real failure and its likely cause, without running anything. Use when a check fails and its log is long.
---
# Find why a run failed

You need the log and what was being run. `scripts/run_checks.py report merge` (or `release`) names the log of each
check that failed. **Read only:** run no tests and edit nothing.

Do not read a long log whole. Search it for `FAILED`, `Failures:`, `error`, `Traceback` and `exit`, then read around
the first hit. Tell the first failure from those that it caused.

Report:

- the step or example that failed, with its `--match` line if it is from hspec;
- the error, quoted briefly;
- the file and line it points to, in the code or the script;
- the likely cause, and how sure you are;
- which it is: a fault in the product, a fault in the test, something the computer lacks, or load.

Suggest a fix in one line at most.
