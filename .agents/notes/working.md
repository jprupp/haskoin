# Working in the repositories

## Layout

- Each package is a repository and a submodule here under `repos/`, maintained from here. The submodules are the only
  pins between them.
- A package has no `stack.yaml`, flake or other Nix file, but haskoin-indexer and haskoin-wallet, which keep their
  upstream's. The flake here builds those too, against the packages in `repos/`; the `stack.yaml` does not.
- Checks run locally. The indexer and wallet also keep GitHub workflows that call the shared workflow in tools.
- Issues and pull requests are open in every package's repository.
- Agents read `AGENTS.md`. A `CLAUDE.md` beside one can keep a tool from reading it.
- rocksdb-haskell and rocksdb-query are archived.

## GitHub rules

- Every repository keeps its tags: none can be moved or deleted.
- A push sends the packages first and this repository last, so that it never names a commit that GitHub lacks:
  `git push --recurse-submodules=on-demand`.
- All but haskoin-indexer and haskoin-wallet refuse unsigned commits and tags. A button merge of a pull request is
  signed by GitHub, "rebase and merge" is not, and a contributor's unsigned commits land only squashed.
- A new repository of the project needs the same rules.

## Traps

- A change in a library is in a program only once that program is built with it.
- Push over SSH remotes: a push over HTTPS asks for a password in a window.
- A new worktree for a helper may start from master. Commit your base first and give the helper that commit to reset
  to.
- A submodule is often on a detached HEAD, where a commit moves no branch. After a push, compare the remote branch
  (`git ls-remote`) with the commit you tested.

## haskoin-indexer and haskoin-wallet

- "All packages" includes them: neither is frozen. Their master is their upstream's with our commits on top. To take
  the upstream's, reset master to it and apply our commits again.
- The other packages are built as if these two did not exist: neither holds back a change.
- Their upstreams do not sign, so there only our commits are signed.
- Upstream is not offered our updates of compilers and bounds.
