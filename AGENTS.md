# clew-proxy

Develop Paseo changes on a linked worktree. Do not commit from the primary `main` checkout.

## Safety

- `scripts/verify.sh` is the Windows build and end-to-end check. It needs CMake, a built `clew.exe`, and an administrator shell. Do not use it as the Linux worktree test.
- Do not commit `clew.json`, proxy addresses, tokens, or build output.
- Do not edit release assets or third-party `WinDivert` files for a Paseo-only change.

## Paseo

- Workspace commands are `test`, `lint`, and `cleanup-branches`.
- `test` syntax-checks tracked shell scripts and runs the offline Paseo fixture tests.
- Teardown runs `.paseo/cleanup-branches.sh --teardown` with a 30000 ms timeout. It removes only merged local branches and disposable build caches inside the linked worktree.
- This repository is on GitHub. Sync `origin/main` before deleting the local feature branch, and fast-forward only with `git merge --ff-only`.
