#!/usr/bin/env python3
"""Host tests for local RPM selection in guest/ornn-packages.py.

Covers BR5.1 (damaged project records are skipped with a warning) and
BR5.2 (several local builds of one package exit 4) of ornn install, and the
BuildRequires resolution of ornn build (U3 BR2.1-BR2.3). The guest rpm module
is replaced by a fake, so the tests run without RPM:

    python3 -I tests/ornn-packages-test.py -v
"""
import contextlib
import importlib.util
import io
import json
import pathlib
import sys
import tempfile
import types
import unittest

# Keep the loaded guest scripts from leaving __pycache__ in the checkout.
sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parent.parent
HELPER = ROOT / "guest" / "ornn-packages.py"
ARCH = "x86_64"
DIGEST = "a" * 32
OTHER = "b" * 32


def load_helper():
    spec = importlib.util.spec_from_file_location("ornn_packages", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LESS, GREATER, EQUAL = 2, 4, 8


def version_key(evr):
    return [int(part) for part in evr.replace("-", ".").split(".")]


class Capability:
    """A requirement or provide: NAME, or NAME with sense FLAGS and EVR."""

    def __init__(self, name, flags=0, evr=""):
        self.name, self.flags, self.evr = name, flags, evr

    def N(self):
        return self.name

    def Compare(self, other):
        """Like rpm: names match and the version ranges overlap.

        The fake supports unversioned capabilities and "=" provides only.
        """
        if self.name != other.name:
            return False
        if not self.flags or not other.flags:
            return True
        have, want = version_key(other.evr), version_key(self.evr)
        return bool((have < want and self.flags & LESS)
                    or (have == want and self.flags & EQUAL)
                    or (have > want and self.flags & GREATER))


class Header(dict):
    def dsFromHeader(self, tag):
        return [Capability(*entry) if isinstance(entry, list) else Capability(entry)
                for entry in self.get(tag, [])]


def fake_rpm(installed):
    """Return a fake rpm module; package files hold their header as JSON."""
    module = types.ModuleType("rpm")
    module.RPMTAG_PROVIDENAME = "provides"
    module.RPMTAG_REQUIRENAME = "requires"
    module.RPMTAG_FILENAMES = "filenames"
    module.RPMSENSE_LESS = LESS
    module.RPMSENSE_GREATER = GREATER
    module.RPMSENSE_EQUAL = EQUAL
    module.ds = lambda entry, tag: Capability(*entry)

    class error(Exception):
        pass

    def header(data):
        # A versioned package provides "NAME = VERSION", as rpmbuild adds.
        own = [data["name"], EQUAL, data["version"]] if "version" in data else data["name"]
        return Header(name=data["name"], arch=data["arch"],
                      sigmd5=bytes.fromhex(data["sigmd5"]),
                      provides=data.get("provides", [own]),
                      requires=data.get("requires", []),
                      filenames=data.get("filenames", []))

    class TransactionSet:
        def hdrFromFdno(self, package):
            try:
                return header(json.loads(package.read()))
            except ValueError as exc:
                raise error("error reading package header") from exc

        def dbMatch(self, tag, name):
            return [header(h) for h in installed if h["name"] == name]

    module.error = error
    module.TransactionSet = TransactionSet
    return module


class Fixture(unittest.TestCase):
    """A build root with project records and a scratch directory."""

    def setUp(self):
        self.helper = load_helper()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name) / "build"
        self.scratch = pathlib.Path(temporary.name) / "scratch"
        self.scratch.mkdir()
        self.addCleanup(sys.modules.pop, "rpm", None)

    def add_build(self, project, name, digest=DIGEST, built=None,
                  requires=(), run="run.abc123", version=None, files=()):
        target = self.root / project / ARCH
        rpms = target / run / "RPMS" / ARCH
        rpms.mkdir(parents=True, exist_ok=True)
        path = rpms / f"{name}-1-1.{ARCH}.rpm"
        data = {"name": name, "arch": ARCH, "sigmd5": digest,
                "requires": list(requires), "filenames": list(files)}
        if version is not None:
            data["version"] = version
        path.write_text(json.dumps(data))
        record = f"{name}.{ARCH} {digest}\n" if built is None else built
        (target / run / "built").write_text(record)
        (target / ".last-success").write_text(run + "\n")
        return path

    def assert_skipped(self, project, reason, err):
        target = self.root / project / ARCH
        self.assertIn(f"ornn: warning: skipping {target}: ", err)
        self.assertIn(reason, err)


class PackagesTest(Fixture):
    """ornn-packages.py packages: local RPM selection for ornn install."""

    def select(self, *wanted, installed=()):
        sys.modules["rpm"] = fake_rpm(list(installed))
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                self.helper.packages(str(self.root), ARCH, str(self.scratch),
                                     list(wanted))
            except SystemExit as exc:
                code = exc.code
        return out.getvalue().splitlines(), err.getvalue(), code

    def test_local_build_is_selected(self):
        path = self.add_build("alpha", "alpha")
        out, err, code = self.select("alpha")
        self.assertEqual((out, err, code), ([str(path)], "", 0))
        self.assertTrue((self.scratch / "local" / path.name).is_symlink())

    def test_installed_identity_is_not_reinstalled(self):
        self.add_build("alpha", "alpha")
        installed = [{"name": "alpha", "arch": ARCH, "sigmd5": DIGEST}]
        self.assertEqual(self.select("alpha", installed=installed),
                         ([], "", 0))

    def test_unknown_name_falls_back_to_the_repositories(self):
        self.add_build("alpha", "alpha")
        self.assertEqual(self.select("zeta"), (["zeta"], "", 0))

    def test_same_build_dependency_is_selected(self):
        alpha = self.add_build("alpha", "alpha",
                               built=f"alpha.{ARCH} {DIGEST}\n"
                                     f"beta.{ARCH} {OTHER}\n",
                               requires=["beta"])
        beta = alpha.with_name(f"beta-1-1.{ARCH}.rpm")
        beta.write_text(json.dumps({"name": "beta", "arch": ARCH,
                                    "sigmd5": OTHER}))
        out, _, code = self.select("alpha")
        self.assertEqual((out, code), ([str(alpha), str(beta)], 0))

    def test_invalid_last_success_is_skipped(self):
        self.add_build("broken", "omega")
        (self.root / "broken" / ARCH / ".last-success").write_text("../x\n")
        path = self.add_build("good", "alpha")
        out, err, code = self.select("alpha")
        self.assertEqual((out, code), ([str(path)], 0))
        self.assert_skipped("broken", "invalid .last-success entry", err)

    def test_missing_rpm_is_skipped(self):
        self.add_build("broken", "omega",
                       built=f"omega.{ARCH} {DIGEST}\ngone.{ARCH} {OTHER}\n")
        path = self.add_build("good", "alpha")
        out, err, code = self.select("alpha", "omega")
        self.assertEqual((out, code), ([str(path), "omega"], 0))
        self.assert_skipped("broken", "missing RPMs", err)
        self.assertIn(f"gone.{ARCH}", err)

    def test_digest_mismatch_is_skipped(self):
        self.add_build("broken", "omega", built=f"omega.{ARCH} {OTHER}\n")
        out, err, code = self.select("omega")
        self.assertEqual((out, code), (["omega"], 0))
        self.assert_skipped("broken", "differs from its completed build", err)

    def test_missing_built_record_is_skipped(self):
        self.add_build("broken", "omega")
        (self.root / "broken" / ARCH / "run.abc123" / "built").unlink()
        out, err, code = self.select("omega")
        self.assertEqual((out, code), (["omega"], 0))
        self.assert_skipped("broken", "built", err)

    def test_malformed_built_record_is_skipped(self):
        self.add_build("broken", "omega", built="omega\n")
        out, err, code = self.select("omega")
        self.assertEqual((out, code), (["omega"], 0))
        self.assert_skipped("broken", "malformed line", err)

    def test_unreadable_rpm_header_is_skipped(self):
        path = self.add_build("broken", "omega")
        path.write_text("not a header")
        out, err, code = self.select("omega")
        self.assertEqual((out, code), (["omega"], 0))
        self.assert_skipped("broken", "error reading package header", err)

    def test_duplicate_local_builds_exit_4_with_both_paths(self):
        first = self.add_build("one", "alpha")
        second = self.add_build("two", "alpha", digest=OTHER)
        out, err, code = self.select("alpha")
        self.assertEqual((out, code), ([], 4))
        self.assertIn("Multiple local builds provide alpha:", err)
        self.assertIn(f"  {first}\n", err)
        self.assertIn(f"  {second}\n", err)


class BuildRequiresTest(Fixture):
    """ornn-packages.py buildrequires: one Resolution line per capability."""

    def resolve(self, *capabilities, exclude="self", installed=()):
        sys.modules["rpm"] = fake_rpm(list(installed))
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                self.helper.build_requires(str(self.root), ARCH,
                                           str(self.root / exclude),
                                           list(capabilities))
            except SystemExit as exc:
                code = exc.code
        return out.getvalue().splitlines(), err.getvalue(), code

    def test_local_build_satisfying_the_version_is_preferred(self):
        path = self.add_build("producer", "alpha-devel", version="2.1")
        self.assertEqual(self.resolve("alpha-devel >= 2", "alpha-devel"),
                         ([f"local\talpha-devel >= 2\t{path}",
                           f"local\talpha-devel\t{path}"], "", 0))

    def test_unsatisfied_version_falls_back_to_the_repositories(self):
        self.add_build("producer", "alpha-devel", version="2.1")
        self.assertEqual(self.resolve("alpha-devel >= 3", "alpha-devel < 2"),
                         (["repository\talpha-devel >= 3",
                           "repository\talpha-devel < 2"], "", 0))

    def test_file_requirement_matches_the_file_list(self):
        path = self.add_build("producer", "alpha-tools",
                              files=["/usr/bin/alpha-gen"])
        out, _, code = self.resolve("/usr/bin/alpha-gen", "/usr/bin/other")
        self.assertEqual((out, code), ([f"local\t/usr/bin/alpha-gen\t{path}",
                                        "repository\t/usr/bin/other"], 0))

    def test_several_local_builds_are_a_conflict_exit_4(self):
        first = self.add_build("one", "alpha-devel", version="2")
        second = self.add_build("two", "alpha-devel", digest=OTHER, version="2")
        out, _, code = self.resolve("alpha-devel >= 1", "zeta")
        self.assertEqual(code, 4)
        self.assertEqual(out, [f"conflict\talpha-devel >= 1\t{first}\t{second}",
                               "repository\tzeta"])

    def test_own_project_build_is_excluded(self):
        self.add_build("self", "alpha-devel")
        self.assertEqual(self.resolve("alpha-devel"),
                         (["repository\talpha-devel"], "", 0))

    def test_damaged_record_is_skipped(self):
        self.add_build("broken", "alpha-devel", built="alpha-devel\n")
        path = self.add_build("good", "alpha-devel", run="run.def456")
        out, err, code = self.resolve("alpha-devel")
        self.assertEqual((out, code), ([f"local\talpha-devel\t{path}"], 0))
        self.assert_skipped("broken", "malformed line", err)

    def test_no_local_candidate_uses_the_repositories(self):
        self.assertEqual(self.resolve("zeta", "pkgconfig(zeta) >= 1"),
                         (["repository\tzeta",
                           "repository\tpkgconfig(zeta) >= 1"], "", 0))

    def test_rich_dependency_is_left_to_the_repositories(self):
        self.add_build("producer", "alpha")
        self.assertEqual(self.resolve("(alpha or beta)"),
                         (["repository\t(alpha or beta)"], "", 0))

    def test_same_build_requirement_follows_unless_installed(self):
        built = f"alpha.{ARCH} {OTHER}\nalpha-devel.{ARCH} {DIGEST}\n"
        devel = self.add_build("producer", "alpha-devel", built=built,
                               requires=["alpha"])
        alpha = devel.with_name(f"alpha-1-1.{ARCH}.rpm")
        alpha.write_text(json.dumps({"name": "alpha", "arch": ARCH,
                                     "sigmd5": OTHER}))
        out, _, code = self.resolve("alpha-devel")
        self.assertEqual((out, code), ([f"local\talpha-devel\t{devel}",
                                        f"local\talpha\t{alpha}"], 0))
        installed = [{"name": "alpha", "arch": ARCH, "sigmd5": OTHER}]
        out, _, code = self.resolve("alpha-devel", installed=installed)
        self.assertEqual((out, code), ([f"local\talpha-devel\t{devel}"], 0))


if __name__ == "__main__":
    unittest.main()
