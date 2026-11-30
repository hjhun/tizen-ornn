#!/usr/bin/env python3
"""Select an Ornn VM and verify operations on its SDB transport."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import uuid
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZipFile


def invoke(args, timeout=45):
    result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=timeout)
    out = result.stdout.decode(errors="replace").replace("\r", "")
    if result.returncode:
        raise ValueError(out + result.stderr.decode(errors="replace"))
    return out


def remote_status(client, command, timeout=45):
    """Run a guest shell command and return (exit status, output)."""
    # Some SDB clients return zero even when the target command fails.
    tag = "ORNN_RESULT_" + uuid.uuid4().hex
    script = f"( {command} ); printf '\\n{tag}=%d\\n' $?"
    out = invoke([*client, "shell", script], timeout)
    match = re.search(rf"\n{tag}=(\d+)\s*\Z", out)
    if not match:
        raise ValueError("Incomplete SDB response: " + out)
    return int(match[1]), out[:match.start()].strip()


def remote(client, command, timeout=45):
    code, output = remote_status(client, command, timeout)
    if code:
        raise ValueError(f"Guest command exited {code}: {output}")
    return output


# Shares of VMs reserved for automation (Hermes Gerrit jobs). Interactive
# work must never select them; their jobs use their own registered helper.
RESERVED_SHARES = os.environ.get("ORNN_RESERVED_SHARES",
                                 "~/.local/share/hermes").split(os.pathsep)


def qemu_shares():
    """Map each local QEMU's loopback SDB serial to its host share folder.

    Linux only: reads /proc. Returns {} where /proc is unavailable.
    """
    proc = Path("/proc")
    try:
        lines = (proc / "net/tcp").read_text().splitlines()[1:]
    except OSError:
        return {}
    listening = {}
    for line in lines:
        fields = line.split()
        address, port = fields[1].split(":")
        if fields[3] == "0A" and address == "0100007F":
            listening[fields[9]] = int(port, 16)
    shares = {}
    for pid in proc.iterdir():
        if not pid.name.isdigit():
            continue
        try:
            argv = [a.decode(errors="replace")
                    for a in (pid / "cmdline").read_bytes().split(b"\0")]
            if not Path(argv[0]).name.startswith("qemu-system-"):
                continue
            path = next((kv[5:] for a in argv
                         if a.startswith("local,") and "id=hostshare" in a
                         for kv in a.split(",") if kv.startswith("path=")),
                        None)
            if path is None:
                continue
            for fd in (pid / "fd").iterdir():
                match = re.fullmatch(r"socket:\[(\d+)\]", os.readlink(fd))
                if match and match[1] in listening:
                    shares[f"127.0.0.1:{listening[match[1]]}"] = path
        except OSError:
            continue
    return shares


def is_reserved(share):
    if not share:
        return False
    path = Path(share).resolve()
    for root in RESERVED_SHARES:
        root = Path(root).expanduser().resolve()
        if path == root or root in path.parents:
            return True
    return False


def select(sdb, serial, share=None):
    rows = [line.split() for line in invoke([sdb, "devices"]).splitlines()]
    online = [row for row in rows if len(row) >= 3 and row[1] == "device"]
    shares = qemu_shares()
    if serial:
        candidates = [row for row in online if row[0] == serial]
    else:
        # 2.2.0 guests report the model <unknown>; a local QEMU share
        # mapping also identifies an Ornn VM.
        candidates = [row for row in online
                      if row[2] == "tizen-ornn" or row[0] in shares]
    if share:
        wanted = Path(share).expanduser().resolve()
        candidates = [row for row in candidates if row[0] in shares
                      and Path(shares[row[0]]).resolve() == wanted]
    reserved = [row for row in candidates if is_reserved(shares.get(row[0]))]
    if serial and reserved:
        raise ValueError(f"{serial} shares {shares[serial]}, which is reserved "
                         "for automation. Use the developer's VM.")
    candidates = [row for row in candidates if row not in reserved]
    if len(candidates) != 1:
        found = "\n".join(f"  {row[0]} {row[2]} share={shares.get(row[0], '?')}"
                          for row in candidates) or "  (none)"
        raise ValueError("Select one Ornn VM with --serial or --share. "
                         f"Usable candidates:\n{found}")
    client = [sdb, "-s", candidates[0][0]]
    remote(client, 'test -x /usr/local/bin/ornn && test "$(uname -m)" = x86_64')
    print(f"Target {client[-1]} ({candidates[0][2]}) "
          f"share={shares.get(client[-1], '?')}", file=sys.stderr)
    return client


def as_developer(script):
    """Run a guest shell script as tizen under a pseudo-terminal.

    ornn escalates with su - root for installs; su refuses to run without a
    terminal, so a plain su - tizen -c would build but silently skip the
    install. script(1) supplies the pty and -e propagates the exit status.
    """
    inner = "su - tizen -c " + shlex.quote(script)
    return shlex.join(["script", "-qec", inner, "/dev/null"]) + " </dev/null"


def as_root(command):
    """Run a guest shell command as root from a root or tizen SDB session.

    A non-root session reaches root through the existing su - root rule,
    which needs a pseudo-terminal for the same reason as as_developer.
    """
    inner = "su - root -c " + shlex.quote(command)
    return ('if [ "$(id -u)" = 0 ]; then ' + command + "; else " +
            shlex.join(["script", "-qec", inner, "/dev/null"]) +
            " </dev/null; fi")


def with_bconds(names, build, checkout):
    """Wrap a guest build so each %bcond_with name is enabled.

    ornn has no --with option, so the build temporarily appends the rpm
    macro that rpmbuild --with sets to the developer's ~/.rpmmacros and
    restores the previous file, or removes it, when the build ends.
    """
    for name in names:
        if not re.fullmatch(r"[A-Za-z0-9_]+", name):
            raise ValueError("invalid --with name: " + name)
    lines = "".join("%%%%_with_%s --with-%s\\n" % (n, n) for n in names)
    return (
        'm="$HOME/.rpmmacros"; b="$m.ornn-target-bak"; '
        'if [ -e "$b" ]; then echo "stale $b exists" >&2; exit 1; fi; '
        'if [ -e "$m" ]; then cp -p "$m" "$b"; fi; '
        'restore() { if [ -e "$b" ]; then mv -f "$b" "$m"; '
        'else rm -f "$m"; fi; }; trap restore EXIT; '
        "printf '" + lines + "' >> \"$m\"; "
        "cd " + shlex.quote(checkout) + " && " + build)


# ornn status exit codes from docs/ornn-contract.md.
STATUS_FAILURES = {
    2: "the guest ornn does not support status --porcelain; update it",
    7: "an unfinished install remains",
    8: "the project state lock timed out",
    9: "packages are not local",
    11: "ornn status found no recorded build",
}


def check_installed(client, checkout):
    code, status = remote_status(client, as_developer(
        "cd " + shlex.quote(checkout) + " && ornn status --porcelain"))
    print(status)
    if code == 0:
        return
    rows = [line.split("\t") for line in status.splitlines()]
    stale = [row[0] for row in rows if len(row) == 4 and row[1] != "local"]
    reason = STATUS_FAILURES.get(code, f"ornn status exited {code}")
    raise ValueError("Built RPMs are not installed: " + reason +
                     (": " + ", ".join(stale) if stale else ""))


def install_rpms(client, files, allow_unsigned):
    stage = remote(client, "mktemp -d /var/tmp/ornn-deploy.XXXXXXXX")
    if not re.fullmatch(r"/var/tmp/ornn-deploy\.[A-Za-z0-9]+", stage):
        raise ValueError("Unexpected guest staging path: " + stage)
    identities = {}
    paths = []
    try:
        for i, file in enumerate(files):
            path = f"{stage}/{i}.rpm"
            invoke([*client, "push", str(file), path], 180)
            with file.open("rb") as source:
                digest = hashlib.sha256()
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(block)
            if remote(client, f"sha256sum {path}").split()[0] != digest.hexdigest():
                raise ValueError(f"Transfer checksum differs for {file}")
            name, arch, identity = remote(client, f"rpm -qp --qf '%{{NAME}} %{{ARCH}} %{{SIGMD5}}' {path}").split()
            if arch not in ("x86_64", "noarch") or not re.fullmatch(r"[a-fA-F0-9]{32}", identity):
                raise ValueError(f"Unsupported guest RPM: {name} {arch} {identity}")
            key = f"{name}.{arch}"
            if key in identities:
                raise ValueError(f"Duplicate RPM for {key}")
            identities[key] = identity
            paths.append(path)
        args = ["/usr/bin/zypper", "--non-interactive", "install", "--no-recommends", "--force"]
        if allow_unsigned:
            args.append("--allow-unsigned-rpm")
        command = shlex.join([*args, "--", *paths])
        print(remote(client, as_root(command), 300))
        for key, expected in identities.items():
            actual = remote(client, "rpm -q --qf '%{SIGMD5}' -- " + shlex.quote(key))
            if actual != expected:
                raise ValueError(f"Installed RPM differs for {key}: {actual}")
            print(f"Verified {key} {actual}")
    finally:
        remote(client, f"rm -rf -- {stage}")


def install_tpk(client, file):
    with ZipFile(file) as package:
        manifest = ET.fromstring(package.read("tizen-manifest.xml"))
    name, version = manifest.attrib["package"], manifest.attrib["version"]
    out = invoke([*client, "install", str(file)], 180)
    print(out)
    if not (f"pkgid[{name}] key[end] val[ok]" in out or
            re.search(r"^processing result\s*:\s*success\s*$", out, re.I | re.M)):
        raise ValueError("SDB did not confirm installation")
    info = remote(client, "pkginfo --pkg " + shlex.quote(name))
    if f"Version: {version}" not in info.splitlines() or "Type: tpk" not in info.splitlines():
        raise ValueError(f"Expected TPK {name} {version}; guest reported:\n{info}")
    print(f"Verified TPK registration {name} {version}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdb", default="sdb", help="host SDK sdb executable")
    parser.add_argument("--serial", help="serial from the first column of sdb devices")
    parser.add_argument("--share", help="select the VM whose host share folder is PATH")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("devices", help="list the SDK's devices")
    sub.add_parser("probe", help="read guest account, architecture and Tizen release")
    command = sub.add_parser("exec", help="execute a program on the guest as the SDB user")
    command.add_argument("argv", nargs=argparse.REMAINDER)
    build = sub.add_parser("build", help="build a guest checkout as the developer via SDB")
    build.add_argument("checkout", help="absolute guest checkout path")
    build.add_argument("--spec", help="spec path relative to the checkout or absolute")
    build.add_argument("--target", choices=["x86_64", "armv7l", "aarch64"])
    build.add_argument("--no-install", action="store_true", help="only produce RPMs")
    build.add_argument("--out", help="guest RPM export directory")
    build.add_argument("--timeout", type=int, default=1800, metavar="SECONDS")
    build.add_argument("--with", dest="with_", action="append", default=[],
                       metavar="BCOND",
                       help="enable a spec %%bcond_with option (repeatable)")
    rpm = sub.add_parser("install-rpm", help="install and verify a set of host RPMs")
    rpm.add_argument("--allow-unsigned", action="store_true", help="accept these unsigned local development RPMs")
    rpm.add_argument("files", nargs="+", type=Path)
    tpk = sub.add_parser("install-tpk", help="install a signed native TPK and check registration")
    tpk.add_argument("file", type=Path)
    args = parser.parse_args()
    if args.action == "devices":
        print(invoke([args.sdb, "devices"]), end="")
        return
    client = select(args.sdb, args.serial, args.share)
    if args.action == "probe":
        print(remote(client, 'id -un && uname -m && cat /etc/os-release'))
    elif args.action == "exec":
        if not args.argv:
            parser.error("exec requires a guest program")
        print(remote(client, shlex.join(args.argv)))
    elif args.action == "build":
        if not args.checkout.startswith("/") or args.timeout <= 0:
            parser.error("build requires an absolute guest checkout path and positive timeout")
        argv = ["ornn", "build"]
        for option in ("spec", "target", "out"):
            if getattr(args, option):
                argv.extend(["--" + option, getattr(args, option)])
        if args.no_install:
            argv.append("--no-install")
        script = "cd " + shlex.quote(args.checkout) + " && exec " + shlex.join(argv)
        if args.with_:
            script = with_bconds(args.with_, shlex.join(argv), args.checkout)
        print(remote(client, as_developer(script), args.timeout))
        if not args.no_install and args.target in (None, "x86_64"):
            check_installed(client, args.checkout)
    elif args.action == "install-rpm":
        install_rpms(client, [p.resolve(strict=True) for p in args.files], args.allow_unsigned)
    else:
        install_tpk(client, args.file.resolve(strict=True))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, BadZipFile, ET.ParseError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
