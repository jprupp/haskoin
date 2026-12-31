# Contributing

Open issues and pull requests in the [package repository](README.md#packages).
For a question about several packages or if you are unsure where it belongs,
[open an umbrella issue](https://github.com/jprupp/haskoin/issues) and link any related branches.

Work in the [umbrella checkout](DEVELOPMENT.md#3-the-code). Use the same feature branch
name in each repository you change. Sign commits and run the
[daily checks](DEVELOPMENT.md#daily-workflow) in each changed package.

Cover changed behaviour with tests, update the affected documentation and describe user-visible
changes under the next version in `CHANGELOG.md` following [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).
Include the commands you ran and any skipped checks in the pull request.

For changes across packages, merge dependencies first. Update the umbrella submodule commits
last so a fresh clone can fetch every commit it names.
