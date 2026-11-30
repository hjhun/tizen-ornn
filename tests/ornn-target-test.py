#!/usr/bin/env python3
"""Host tests for the install-rpm and status checks of ornn_target.py.

Covers BR8.1 (guest staging under /var/tmp), BR8.2 (su - root under a
pseudo-terminal) and the exit-code based status check. SDB is replaced by
fakes, so no VM is needed:

    python3 -I tests/ornn-target-test.py -v
"""
import hashlib
import importlib.util
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

# Keep the loaded guest scripts from leaving __pycache__ in the checkout.
sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = (ROOT / "guest" / "dev-setup" / "skills" / "tizen-ornn-development"
          / "scripts" / "ornn_target.py")
STAGE = "/var/tmp/ornn-deploy.AbC12345"
IDENTITY = "c" * 32
CLIENT = ["sdb", "-s", "127.0.0.1:26101"]


def load_target():
    spec = importlib.util.spec_from_file_location("ornn_target", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeGuest:
    """Answer the guest commands install_rpms sends and record them."""

    def __init__(self, files, stage=STAGE):
        self.files = files
        self.stage = stage
        self.commands = []

    def remote(self, client, command, timeout=45):
        self.commands.append(command)
        if command.startswith("mktemp -d "):
            return self.stage
        if command.startswith("sha256sum "):
            index = int(command.rsplit("/", 1)[1].split(".")[0])
            data = self.files[index].read_bytes()
            return hashlib.sha256(data).hexdigest() + " " + command.split()[1]
        if command.startswith("rpm -qp "):
            return f"alpha x86_64 {IDENTITY}"
        if command.startswith("rpm -q "):
            return IDENTITY
        return ""


class InstallRpmTest(unittest.TestCase):

    def setUp(self):
        self.target = load_target()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.rpm = pathlib.Path(temporary.name) / "alpha.rpm"
        self.rpm.write_bytes(b"fake rpm payload")

    def install(self, guest):
        with mock.patch.object(self.target, "remote", guest.remote), \
             mock.patch.object(self.target, "invoke") as invoke, \
             mock.patch("builtins.print"):
            self.target.install_rpms(CLIENT, [self.rpm], True)
        return invoke

    def test_staging_directory_is_under_var_tmp(self):
        guest = FakeGuest([self.rpm])
        invoke = self.install(guest)
        self.assertEqual(guest.commands[0],
                         "mktemp -d /var/tmp/ornn-deploy.XXXXXXXX")
        invoke.assert_called_once_with(
            [*CLIENT, "push", str(self.rpm), f"{STAGE}/0.rpm"], 180)
        self.assertEqual(guest.commands[-1], f"rm -rf -- {STAGE}")

    def test_non_root_install_runs_su_under_script(self):
        guest = FakeGuest([self.rpm])
        self.install(guest)
        install = [c for c in guest.commands if "zypper" in c]
        self.assertEqual(len(install), 1)
        self.assertIn('if [ "$(id -u)" = 0 ]; then /usr/bin/zypper', install[0])
        self.assertIn("script -qec 'su - root -c ", install[0])
        self.assertIn(f"{STAGE}/0.rpm", install[0])
        self.assertIn("--allow-unsigned-rpm", install[0])

    def test_unexpected_staging_path_is_rejected(self):
        guest = FakeGuest([self.rpm],
                          stage="/home/owner/share/tmp/ornn-deploy.AbC12345")
        with self.assertRaisesRegex(ValueError, "Unexpected guest staging"):
            self.install(guest)

    def test_as_root_keeps_root_sessions_direct(self):
        command = self.target.as_root("/usr/bin/zypper install x")
        self.assertTrue(command.startswith(
            'if [ "$(id -u)" = 0 ]; then /usr/bin/zypper install x; else script'))
        self.assertTrue(command.endswith(" </dev/null; fi"))


class CheckInstalledTest(unittest.TestCase):

    def setUp(self):
        self.target = load_target()

    def check(self, code, output=""):
        status = mock.Mock(return_value=(code, output))
        with mock.patch.object(self.target, "remote_status", status), \
             mock.patch("builtins.print"):
            self.target.check_installed(CLIENT, "/home/tizen/work/alpha")
        return status.call_args.args[1]

    def test_zero_exit_passes_and_uses_porcelain(self):
        command = self.check(0, f"alpha.x86_64\tlocal\t{IDENTITY}\t{IDENTITY}")
        self.assertIn("ornn status --porcelain", command)
        self.assertIn("su - tizen -c", command)

    def test_not_local_lists_the_packages(self):
        rows = (f"alpha.x86_64\tlocal\t{IDENTITY}\t{IDENTITY}\n"
                f"beta.x86_64\tdifferent\t{IDENTITY}\t{'d' * 32}\n"
                "ornn: status: 1 package(s) are not local")
        with self.assertRaisesRegex(ValueError,
                                    r"packages are not local: beta\.x86_64$"):
            self.check(9, rows)

    def test_unfinished_install_is_reported(self):
        with self.assertRaisesRegex(ValueError, "unfinished install"):
            self.check(7)

    def test_missing_record_is_reported(self):
        with self.assertRaisesRegex(ValueError, "no recorded build"):
            self.check(11)


class RemoteStatusTest(unittest.TestCase):

    def setUp(self):
        self.target = load_target()
        fixed = types.SimpleNamespace(uuid4=lambda: types.SimpleNamespace(hex="t"))
        patcher = mock.patch.object(self.target, "uuid", fixed)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_status_and_output_are_separated(self):
        with mock.patch.object(self.target, "invoke",
                               return_value="hello\nORNN_RESULT_t=9\n"):
            self.assertEqual(self.target.remote_status(CLIENT, "true"),
                             (9, "hello"))

    def test_remote_still_raises_on_failure(self):
        with mock.patch.object(self.target, "invoke",
                               return_value="bad\nORNN_RESULT_t=3\n"):
            with self.assertRaisesRegex(ValueError, "Guest command exited 3: bad"):
                self.target.remote(CLIENT, "false")


if __name__ == "__main__":
    unittest.main()
