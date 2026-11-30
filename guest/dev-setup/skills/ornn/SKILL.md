---
name: ornn
description: Build Tizen platform RPMs inside an Ornn QEMU guest as the tizen account, use locally built APIs in dependent checkouts, judge results by the ornn exit code, and restore server packages with the guest ornn CLI.
---

# Develop RPMs inside the Ornn guest

Run `ornn` only as the `tizen` account from the package checkout root. First run `id -un` and confirm it prints `tizen`. If it prints `root`, switch with `su - tizen` before any ornn command. From `owner` or another account, which cannot become `tizen` without a password, return to the guest console or use the host helper of the tizen-ornn-development skill; ornn rejects every other user with exit code 3 and does no work. On the host, `tizen-ornn console` attaches to the guest console, which logs in as `tizen`. Check `ornn --help` and `ornn COMMAND --help` for the options supported by the installed guest tool. `docs/ornn-contract.md` in the tizen-ornn source repository is the authoritative contract; this skill and the `--help` texts follow it.

## Build

- Use `ornn build` for an x86_64 development build by default. A successful native build installs all newly built subpackages system-wide. To build and run `%check` without installing the result, use `ornn build --no-install`. A cross build (`--target armv7l` or `--target aarch64`) only produces RPMs.
- Each missing BuildRequires comes first from the last successful local build of another project, then from the configured repositories. ornn prints `ornn: using local build PATH for CAPABILITY` for each local choice. If several local builds provide the same requirement, the build stops with exit code 4; run `ornn clean` in the obsolete checkout.
- Build a producer before its consumer. For example, build `bundle`, then run `ornn build` in the `rpc-port` checkout. The consumer uses the installed headers and libraries. For the same version and release, compare the RPM file and installed package with `rpm -qp --qf '%{SIGMD5}\n' FILE.rpm` and `rpm -q --qf '%{SIGMD5}\n' NAME`.
- RPM runs the spec's `%check` during the build. For a gtest suite registered with CTest, check that this section invokes `ctest` in the configured build directory and propagates its failure. Count the tests and skips in the output. A package without a test command can still produce an RPM.
- When Ornn generates a missing local `%{name}-%{version}.tar.gz`, it uses current contents of Git-tracked files. New source files enter the archive after `git add`. Use `--spec FILE` to disambiguate multiple specs.
- The build path printed at startup is under `/home/tizen/share/build/<project>/<target>/run.*/`. When another checkout with the same name owns `<project>`, Ornn uses `<project>-<hash8>`. Inspect `build.log`, `BUILD`, `BUILDROOT` and `RPMS` there even after a failed check. Run `ornn clean` in the checkout to remove its workspaces and legacy marked `Build/`. External `--out` exports and installed packages are kept.
- Every command accepts `--wait SECONDS` before or after the command name. Without it ornn waits for a busy lock and prints `ornn: waiting for TARGET (PATH)` once. `--wait 0` fails at once. A lock timeout exits 8. Use a finite `--wait` in unattended jobs.

## Judge the result by the exit code

Decide success or failure from the ornn exit code, not from the absence of error text. A failing command ends stderr with `ornn: STAGE: CAUSE`, followed by `(TOOL exit N)` when a tool such as zypper, rpm or rpmbuild failed.

| code | name | meaning |
|---|---|---|
| 0 | ok | Success. |
| 1 | internal | Unexpected internal error. |
| 2 | usage | Invalid arguments or spec selection. |
| 3 | account | The effective user is not `tizen`. |
| 4 | dependency | BuildRequires or package resolution, download or installation failed. |
| 5 | build | rpmbuild failed before `%check`. |
| 6 | check | `%check` failed. |
| 7 | install | Installing the result failed or an unfinished install remains. |
| 8 | lock-timeout | A lock wait exceeded `--wait`. |
| 9 | not-local | `ornn status`: a package is not the local build. |
| 10 | partial | `ornn restore`: local-only packages were skipped, the rest restored. |
| 11 | no-record | `ornn status` or `ornn restore`: no record for this project. |
| 12 | workspace-conflict | `ornn build`: both workspace names belong to other checkouts. |

## Check the installed state

Run `ornn status --porcelain` from the project root after an installing build. Each line is tab-separated `NAME.ARCH`, `STATUS`, `LOCAL_ID` and `INSTALLED_ID`; `-` marks no identity. STATUS is `local`, `different`, `missing` or `unknown`. Exit code 0 means every package is `local`, 9 means at least one is not, 7 means an unfinished install remains and 11 means this project has no recorded build. After an interrupted install, retry the same package set or run `ornn restore`.

## Install, uninstall and restore

- Use `ornn install NAME` from any directory to install the latest successful local producer's package or fetch a missing package from the repository. `ornn uninstall NAME` removes that package if installed dependents permit it. Set remote RPM-MD URLs with repeated `url = https://...` lines under `[repos]` in `~/.ornn.conf`, highest priority first. Without a config the system Zypper repositories apply.
- To switch back to the configured server RPMs, run `ornn restore` from the original project directory, including after `ornn clean`. Use `ornn restore NAME...` for specific installed packages. Restore fetches the repository version for each installed architecture. Exit code 0 means every package was restored; 10 means local-only packages without a server counterpart were skipped and listed. A skipped package needs a separate decision.

## Limits

A successful ornn build does not guarantee that gbs or OBS builds succeed. ornn builds natively in the running guest against its installed packages and configured repositories, while gbs and OBS build in a clean isolated root from the project's build profile. Verify release quality with the project's own GBS build and on the target device separately.

## Report

When reporting ornn work (for example in a Gerrit review, a self-fix or a [Request] reply), include every item below under these exact labels.

- **Command run**: the exact ornn command line and the guest checkout path.
- **Exit code**: the ornn exit code and its name from the table above.
- **%check tests and skips**: the number of tests run, failed and skipped, or that the spec has no test command.
- **ornn status --porcelain output**: the lines and the exit code, or why the build did not install.
- **Not verified by gbs/OBS**: state that the result can differ from a gbs or OBS build and which of those, if any, was run.
