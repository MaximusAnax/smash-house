# For coding agents

Read [CONTRIBUTING.md](CONTRIBUTING.md) first: how to run the board locally,
the tests, and what must never be committed.

## Start from the latest main

Before starting work, run `git fetch origin` and bring the copy up to date with
`origin/main`.

- On `main` with no local changes: fast-forward with `git pull --ff-only`.
- On another branch, or with uncommitted changes: discard nothing. No stash,
  reset or checkout to make the pull possible. Say how far behind the copy is,
  and start new work on a branch cut from `origin/main`.

Changes reach `main` through a pull request that an approver merges.
