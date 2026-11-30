#!/usr/bin/env python3
"""Check snapshot selection and mirror routing without contacting upstream."""
import hashlib
import os
from pathlib import Path
import runpy
import sys
import tempfile
import xml.etree.ElementTree as ET
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from image_source import ImageSource
from kernel_source import resolve as resolve_kernel
from image_recipe import package_rows, validate_kickstart, verify_installed

repositories = runpy.run_path(str(SCRIPTS / "tizen-image"))["repositories"]
RELEASE = "tizen-10.1-unified_20261119.053314"
BASE = "tizen-10.1-base_20261118.084133"
MIRROR = "https://mirror.example.test/platform/10.1/"


class ImageSourceTest(unittest.TestCase):
    def config(self, repository, snapshot=RELEASE):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "image.toml"
        path.write_text(f'repository = "{repository}"\nsnapshot = "{snapshot}"\n')
        with patch.dict(os.environ, TIZEN_IMAGE_CONFIG=str(path)):
            return ImageSource.load()

    def test_config_selects_origin_and_dated_archive(self):
        source = self.config(MIRROR.rstrip("/"))
        self.assertEqual(source.base_url, MIRROR)
        self.assertEqual(source.resolve(None), RELEASE)
        self.assertEqual(source.resolve(source.archive_url(RELEASE)), RELEASE)
        with self.assertRaises(ValueError):
            source.resolve(source.archive_url(RELEASE).replace("mirror.", "other."))

    def test_rejects_credentials_and_ambiguous_repositories(self):
        for repository in ("http://mirror.example.test", "https://u:p@server/",
                           "https://server/tree?token=123", "https://server/tree#a"):
            with self.subTest(repository=repository), self.assertRaises(ValueError):
                self.config(repository)

    def test_latest_resolves_to_immutable_release(self):
        source = self.config(MIRROR)
        with patch("image_source.read_url", return_value=f"<build><id>{RELEASE}</id></build>".encode()) as read:
            self.assertEqual(source.resolve("latest"), RELEASE)
            read.assert_called_once_with(MIRROR + "Tizen-10.1-Unified/latest/build.xml")
        with patch("image_source.read_url", return_value=b"<build><id>latest</id></build>"), self.assertRaises(ValueError):
            source.resolve("latest")

    def test_reference_alias_in_config_resolves_to_dated_release(self):
        source = self.config(MIRROR, "reference")
        self.assertEqual(source.snapshot, "reference")
        build = f"<build><id>{RELEASE}</id></build>".encode()
        for value in (None, "reference"):
            with self.subTest(value=value), patch("image_source.read_url", return_value=build) as read:
                self.assertEqual(source.resolve(value), RELEASE)
                read.assert_called_once_with(MIRROR + "Tizen-10.1-Unified/reference/build.xml")
        with patch("image_source.read_url", return_value=build) as read:
            self.assertEqual(self.config(MIRROR, "latest").resolve(None), RELEASE)
            read.assert_called_once_with(MIRROR + "Tizen-10.1-Unified/latest/build.xml")
        with patch("image_source.read_url", return_value=b"<build><id>reference</id></build>"), self.assertRaises(ValueError):
            source.resolve(None)

    def test_rejects_unknown_alias(self):
        for snapshot in ("stable", "Reference", "reference/"):
            with self.subTest(snapshot=snapshot), self.assertRaisesRegex(ValueError, "reference or a dated"):
                self.config(MIRROR, snapshot)
        source = self.config(MIRROR)
        with patch("image_source.read_url") as read:
            with self.assertRaisesRegex(ValueError, "expected latest, reference"):
                source.resolve("stable")
            with self.assertRaisesRegex(ValueError, "unknown snapshot alias"):
                source.alias("stable")
            read.assert_not_called()
        with self.assertRaisesRegex(ValueError, "must be a dated"):
            ImageSource.validated(MIRROR, "reference", "kernel repository", aliases=())

    def test_profile_recipe_and_package_verification(self):
        profile = "alternate-emulator"
        source = ImageSource.validated(MIRROR, RELEASE, "test", profile)
        self.assertIn(f"/images/emulator/{profile}/{RELEASE}_{profile}.tar.gz", source.archive_url(RELEASE))
        image = ET.fromstring('<image><partition mountpoint="/" fstype="ext4" fslabel="root" size="42"/></image>')
        recipe = ("part / --fstype=ext4 --size=42 --label=root\n%packages\nshell\n%end\n"
                  "%post\nrpm -e tool --nodeps\n%end\n%post --nochroot\nrpm -e shell --nodeps\n%end")
        inventory = package_rows(["shell.x86_64 1.0-1", "tool.noarch 2-1"])
        self.assertEqual(validate_kickstart(recipe, image, inventory), (["shell"], ["tool"]))
        with self.assertRaises(ValueError):
            validate_kickstart(recipe.replace("size=42", "size=40"), image, inventory)
        with self.assertRaises(ValueError):
            validate_kickstart(recipe.replace("\nshell\n", "\nabsent\n"), image, inventory)
        with patch("image_recipe.subprocess.check_output", return_value="shell.x86_64 1.1-1\n"):
            with self.assertRaisesRegex(ValueError, "missing or changed"):
                verify_installed("/image", {("shell.x86_64", "1.0-1")})

    def test_kernel_follows_boot_inventory_version_and_revision(self):
        vcs = "platform/kernel/linux-rpi#" + "b" * 40
        version = "6.18.3-4"
        sha = "c" * 64
        filename = f"rpi4-linux-kernel-{version}.src.rpm"
        pkg = ET.fromstring(f'<package><arch>src</arch><version ver="6.18.3" rel="4" vcs="{vcs}"/>'
                            f'<checksum type="sha256">{sha}</checksum><location href="{filename}"/></package>')
        for arch, prefix in (("armv7l", "arm"), ("aarch64", "arm64")):
            profile = f"tizen-boot-{arch}-rpi"
            name = f"{RELEASE}_{profile}.packages"
            row = f"{prefix}-rpi4-linux-kernel.{arch} {version} {vcs}".encode()
            sums = f"{hashlib.sha256(row).hexdigest()}  {name}".encode()
            with self.subTest(arch=arch), patch("kernel_source.read_url", side_effect=[row, sums]) as read:
                with patch("kernel_source.primary_index", return_value=(None, None, [pkg])):
                    url, digest, revision, ver = resolve_kernel(MIRROR, RELEASE, arch)
                    self.assertEqual((digest, revision, ver), (sha, vcs, "6.18.3"))
                    self.assertTrue(url.endswith("/source/" + filename))
                    self.assertTrue(read.call_args_list[0].args[0].endswith(f"/{profile}/{name}"))
            with patch("kernel_source.read_url", side_effect=[row, sums]), self.assertRaisesRegex(ValueError, "one source RPM"):
                with patch("kernel_source.primary_index", return_value=(None, None, [pkg, pkg])):
                    resolve_kernel(MIRROR, RELEASE, arch)

    def test_original_build_metadata_on_a_mirror(self):
        build = f"""
        <build><id>{RELEASE}</id><base_id url="http://download.tizen.org/snapshots/TIZEN/Tizen-10.1/Tizen-10.1-Base/">{BASE}</base_id>
        <buildtargets>
        <buildtarget name="emulator"><archs><arch>x86_64</arch></archs><repo type="binary">repos/emulator/packages</repo></buildtarget>
        <buildtarget name="standard"><archs><arch>armv7l</arch></archs><repo type="binary">repos/standard/packages</repo></buildtarget>
        </buildtargets></build>"""
        urls = repositories(build, RELEASE, MIRROR)
        self.assertEqual(urls["tizen-base"], MIRROR + f"Tizen-10.1-Base/{BASE}/repos/standard/packages/")
        for name in ("emulator", "standard"):
            self.assertEqual(urls["tizen-" + name], MIRROR + f"Tizen-10.1-Unified/{RELEASE}/repos/{name}/packages/")


if __name__ == "__main__":
    unittest.main()
