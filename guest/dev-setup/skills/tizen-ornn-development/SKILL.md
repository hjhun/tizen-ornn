---
name: tizen-ornn-development
description: Develop and verify Tizen applications and platform RPMs on a tizen-ornn x86_64 QEMU VM, either by deploying host-built artifacts over SDB or by building inside its developer console.
---

# Tizen Ornn development

Choose the loop that fits the user's checkout and artifacts.

- **Host checkout or existing RPM/TPK** — keep the project's SDK or GBS build on the host. Select the Ornn instance, install the resulting artifact, and exercise it in the guest. Read [host deployment](references/host-deployment.md).
- **Guest checkout, spec edits, or dependent platform packages** — use the Ornn developer console and the guest's own compiler, RPM database and test dependencies. Read [guest development](references/guest-development.md).

On the **host**, `python3 scripts/ornn_target.py probe` from this skill's directory selects the single usable Ornn VM and prints its serial, host share folder, user, architecture and OS. Use `py -3` on Windows. With several VMs, pass `--serial SERIAL` or `--share HOST_PATH` **before** the subcommand. In the **guest**, start with `id -un`, `uname -m` and `ornn --help`.

**Never use a VM reserved for automation.** Hermes Gerrit jobs own the VM whose share is under `~/.local/share/hermes/` (for example `ornn-pilot/store/share`) and reach it only through their registered helper. On Linux the helper maps each local QEMU's loopback SDB port to its `-fsdev` share path, skips reserved VMs during auto-selection and refuses them even when passed with `--serial`. `ORNN_RESERVED_SHARES` (`os.pathsep`-separated) overrides the reserved roots. A reserved VM can report the model `tizen-ornn` while the developer's VM reports `<unknown>`, so never pick a VM by model name alone. The serial changes on each boot.

In the guest, `id -un` must print `tizen` before any `ornn` command. Judge every ornn build by its exit code: `docs/ornn-contract.md` in the tizen-ornn source repository defines codes 0-12, and the ornn skill summarizes them with the report items Hermes must include.

A deployment can replace guest system packages. Use the artifact and VM the user selected. Report the host artifact, target serial, installed identity and the behavior actually observed. For a library, exercise a consumer. For an app, distinguish package registration, launch and the requested UI behavior. For a service, check the service operation the change affects.
