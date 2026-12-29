---
name: bench-report
description: Compare the benchmark results of two runs (criterion, tasty-bench or the benchmarks of haskoin-store) and report what changed beyond noise. Use after running the same benchmarks on two versions. It does not run them.
---
# Compare two benchmark runs

You need the two results and what differs between them. **Read only:** run nothing and edit nothing.

Both runs must be of the same benchmarks, on the same computer, with the same settings, built with optimisation
(`haskell-dev` builds without it). If they are not, say so first.

Match the benchmarks by name. For each, take the time or rate of both runs and the change in percent. A change smaller
than the spread that the runs report is noise; without a spread, one under 5 %.

Report a small table of those that changed beyond noise, the worst first; one line for the rest ("N unchanged"); then
what is odd: benchmarks in one run only, very large spreads, different settings.
