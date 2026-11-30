# Develop inside the Ornn guest

On the host, use `tizen-ornn images` and select the image, then attach with `tizen-ornn console --image-dir PATH`. Inside that console, confirm `id -un` returns `tizen`. Guest `/home/tizen` holds the developer's local checkout. Guest `/home/tizen/share` maps the configured host folder. To edit on the host and compile in the VM, open the same checkout through that shared folder. Host `tizen-ornn share-dir PATH` selects the shared folder for the next boot.

To start the same build from your host terminal, pass the absolute **guest** path. The helper invokes the guest's installed `ornn` as `tizen` under a pseudo-terminal (`script -qec "su - tizen -c ..." /dev/null`), collects the build output and fails when the guest build fails. After a native build that installs, it runs `ornn status` and fails unless every package is `local`. Omit `--no-install` when the requested native build should install its RPMs.

```sh
python3 scripts/ornn_target.py --share ~/.local/tizen-ornn/share build /home/tizen/share/bundle
```

The pseudo-terminal matters. `ornn` installs through `su - root`, and `su` refuses to run without a terminal. A plain `su - tizen -c '...' </dev/null` therefore builds and passes `%check`, then fails the install with `su: must be run from a terminal`; `ornn build` exits 7 (`install`). `ornn status` then reports `Unfinished install` and exits 7 until the same package set is installed or `ornn restore` runs, and a consumer built in that state would link against the old server packages. With a terminal, a developer account in the guest's `root` group escalates without a password (`Password authentication bypassed.`). When running `sdb shell` by hand, use the same `script` wrapper and confirm the result with `ornn status --porcelain`.

The SDB session user is the first line that `probe` prints. It decides how ornn reaches `tizen`:

- `root` (the developer VM): the helper runs `su - tizen` under the pseudo-terminal. No password is needed.
- `tizen`: ornn already runs as the right account. The helper still wraps the build in `su - tizen`, which the image's PAM rules can answer with a password prompt.
- `owner` or another user: the session cannot become `tizen` without a password. Use the Ornn console (`tizen-ornn console --image-dir PATH`) and run `ornn` there.

An SDB session is not interactive, so `su` cannot answer a password prompt. If the helper fails with an `su` authentication or terminal message, do not retry the same command: run the build in the Ornn console as `tizen`, or ask the user to provide a `root` SDB session.

Judge a helper build by its exit status and the status check, not by the build log alone. Exit status 0 means the guest `ornn build` exited 0 and, for an installing native build, `ornn status --porcelain` reported every package `local`. On failure the helper exits non-zero and prints `Guest command exited N: ...`, where N is the guest ornn exit code from `docs/ornn-contract.md` (for example 4 dependency, 5 build, 6 check, 7 install), or `Built RPMs are not installed: REASON` from the status check.

From a Tizen platform checkout in the guest:

```sh
ornn build --help
ornn build
ornn status
```

The default native target is x86_64. A successful native build installs its subpackages system-wide, including same-version replacements. Use `ornn build --no-install` to build only. For a producer/consumer change, build the producer, then build and test the consumer in the same guest. For example, run `ornn build` in `bundle` before building `rpc-port`. The spec's `%check` controls CTest/gtest execution. Inspect actual test counts and skipped cases.

Use the output path reported by the installed guest tool. Each build attempt keeps its tree under `/home/tizen/share/build/<project>/<target>/run.*/`, including CMakeCache.txt, objects and `build.log`, even after a failed check. `ornn clean` clears Ornn-owned build outputs. `ornn install NAME` and `ornn uninstall NAME` manage named packages. `ornn restore` reinstalls the configured server RPMs for the project and can take explicit package names. These actions have different effects on the guest RPM database.

For the preinstalled GUI example in a graphical guest:

```sh
cd /usr/share/tizen-dev/examples/efl-counter
./build.sh "$HOME/ornn-build/app"
tizen-ui-run "$HOME/ornn-build/app/tizen-ui"
```

Exercise the counter in its window. To test distribution of the signed TPK or a platform RPM, copy the artifact into the shared folder and follow the host deployment reference on the host.
