# Contributing

Issues and pull requests for every Haskoin package belong in this repository.

The code itself is in the repository of each package, so a pull request here
moves the submodule of that package to your commit:

1. Fork the package on GitHub, for example `haskoin-core`, and this repository.
2. Commit your change on a branch of your fork of the package, and push it. The
   README of the package says how to build and test it.
3. In your clone of this repository, check out that commit in
   `repos/haskoin-core`, then commit the moved submodule:

   ```sh
   git submodule update --init repos/haskoin-core
   cd repos/haskoin-core
   git fetch https://github.com/YOU/haskoin-core.git YOUR-BRANCH
   git checkout FETCH_HEAD
   cd ../..
   git add repos/haskoin-core
   git commit
   ```

4. Open the pull request here. Name your fork and branch in the text: the
   review reads the change there.

An accepted change goes to the master branch of the package with you as its
author, and the submodule here moves to it.

If that is too much for a small fix, open an issue with a link to your branch.
