# Working in the repositories

## GitHub rules

- Every repository keeps its tags: none can be moved or deleted.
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

"All packages" includes them: neither is frozen. Change them with commits on top of their upstream's master. Do not
offer upstream our updates of compilers and bounds.
