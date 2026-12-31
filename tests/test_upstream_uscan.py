#    test_upstream_uscan.py -- Test getting the upstream source from uscan
#    Copyright (C) 2012 Jelmer Vernooij
#
#    This file is part of brz-debian
#
#    bzr-builddeb is free software; you can redistribute it and/or modify
#    it under the terms of the GNU General Public License as published by
#    the Free Software Foundation; either version 2 of the License, or
#    (at your option) any later version.
#
#    bzr-builddeb is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU General Public License for more details.
#
#    You should have received a copy of the GNU General Public License
#    along with bzr-builddeb; if not, write to the Free Software
#    Foundation, Inc., 51 Franklin St, Fifth Floor, Boston, MA  02110-1301  USA

"""Tests for the upstream uscan module."""

import functools
import http.server
import os
import subprocess
import tarfile
import tempfile
import threading

from ....transport import NoSuchFile
from ....tests import (
    TestCase,
    TestCaseInTempDir,
    TestCaseWithTransport,
)
from ....tests.features import ExecutableFeature
from ..upstream import PackageVersionNotPresent, UpstreamSource
from ..upstream.uscan import (
    UScanOrBranchSource,
    UScanSource,
    UScanError,
    WatchLineWithoutMatchingHrefs,
    _run_dehs_uscan,
    _tarball_versions,
    _xml_report_extract_upstream_version,
    _xml_report_extract_target_paths,
    _xml_report_extract_warnings,
)


class UScanSourceTests(TestCaseWithTransport):
    def setUp(self):
        super().setUp()
        self.tree = self.make_branch_and_tree(".")

    def test_export_watchfile_none(self):
        src = UScanSource(self.tree, "", False)
        self.assertRaises(NoSuchFile, src._export_file, "watch", self.test_dir)

    def test_export_watchfile_top_level(self):
        src = UScanSource(self.tree, "", True)
        self.build_tree(["watch"])
        self.tree.add(["watch"])
        with tempfile.TemporaryDirectory() as tmpdir:
            self.assertIsNot(src._export_file("watch", tmpdir), None)

    def test_export_watchfile(self):
        src = UScanSource(self.tree, "", False)
        self.build_tree(["debian/", "debian/watch"])
        self.tree.smart_add(["debian/watch"])
        with tempfile.TemporaryDirectory() as tmpdir:
            self.assertIsNot(src._export_file("watch", tmpdir), None)

    def make_source(self, versions, options=""):
        """Create a source for a web server that has some versions."""
        self.requireFeature(ExecutableFeature("uscan"))
        os.mkdir("www")
        for v in versions:
            with tarfile.open(f"www/foo-{v}.tar.gz", "w:gz") as tf:
                tf.addfile(tarfile.TarInfo(f"foo-{v}/README"))
        handler = functools.partial(QuietHandler, directory="www")
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever).start()
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/"
        self.build_tree_contents(
            [
                ("debian/",),
                ("debian/watch", f"version=4\n{options}{url} foo-(.+)\\.tar\\.gz\n"),
                (
                    "debian/changelog",
                    "foo (1.0-1) unstable; urgency=low\n\n  * New.\n\n"
                    " -- A <a@example.com>  Mon, 28 Dec 2026 12:00:00 +0000\n",
                ),
            ]
        )
        self.tree.smart_add(["debian"])
        return UScanSource(self.tree, "", False, auto_fix=False)

    def fetch(self, version, versions=("1.0", "1.1"), options=""):
        src = self.make_source(versions, options)
        os.mkdir("target")
        paths = src.fetch_tarballs("foo", version, "target")
        return [os.path.basename(path) for path in paths]

    def test_fetch(self):
        self.assertEqual(["foo_1.1.orig.tar.gz"], self.fetch("1.1"))

    def test_fetch_dfsg_suffix(self):
        self.assertEqual(["foo_1.1+ds.orig.tar.gz"], self.fetch("1.1+ds"))

    def test_fetch_signed_git_tag(self):
        for name in ["uscan", "gpg", "gpgv", "git"]:
            self.requireFeature(ExecutableFeature(name))
        # The path of gpg-agent's socket can't be long.
        gnupghome = tempfile.TemporaryDirectory()
        self.addCleanup(gnupghome.cleanup)
        self.overrideEnv("GNUPGHOME", gnupghome.name)

        def run(*args):
            return subprocess.run(args, check=True, capture_output=True).stdout

        self.addCleanup(run, "gpgconf", "--kill", "all")
        email = "joe@example.com"
        gpg = ["gpg", "--batch", "--passphrase", ""]
        run(*gpg, "--quick-generate-key", email, "ed25519", "sign")
        run("git", "init", "upstream")
        git = ["git", "-C", "upstream"]
        run(*git, "config", "user.name", "Joe")
        run(*git, "config", "user.email", email)
        run(*git, "commit", "--allow-empty", "-m", "Release")
        run(*git, "tag", "-s", "-u", email, "-m", "Release", "v1.1")
        self.build_tree(["debian/", "debian/upstream/", "target/"])
        self.build_tree_contents(
            [
                (
                    "debian/watch",
                    "version=4\n"
                    'opts="mode=git,pgpmode=gittag" \\\n'
                    "file://%s/upstream refs/tags/v([\\d.]+)\n" % self.test_dir,
                ),
                (
                    "debian/changelog",
                    "foo (1.0-1) unstable; urgency=low\n\n  * Release.\n\n"
                    " -- Joe <joe@example.com>  Mon, 02 Nov 2020 22:21:31 -0100\n",
                ),
                (
                    "debian/upstream/signing-key.asc",
                    run("gpg", "--armor", "--export", email),
                ),
            ]
        )
        self.tree.smart_add(["debian"])
        src = UScanSource(self.tree, "", False)
        [path] = src.fetch_tarballs("foo", "1.1", "target")
        self.assertEqual("foo_1.1.orig.tar.gz", os.path.basename(path))
        self.assertPathExists(path)

    def test_fetch_missing(self):
        self.assertRaises(WatchLineWithoutMatchingHrefs, self.fetch, "1.2")

    def test_fetch_dash(self):
        self.assertEqual(
            ["foo_1.1-4.orig.tar.gz"], self.fetch("1.1-4", ["1.1-3", "1.1-4"])
        )

    def test_fetch_mangled(self):
        # Doesn't work with --download-debversion.
        options = "opts=uversionmangle=s/_/./g "
        self.assertEqual(
            ["foo_1.2.0.orig.tar.gz"],
            self.fetch("1.2.0", ["1_1_0", "1_2_0"], options),
        )

    def test_fetch_mangled_not_newest(self):
        options = "opts=uversionmangle=s/_/./g "
        self.assertRaises(
            WatchLineWithoutMatchingHrefs,
            self.fetch,
            "1.1.0",
            ["1_1_0", "1_2_0"],
            options,
        )

    def test_latest_version(self):
        src = self.make_source(["1.0", "1.1"])
        self.assertEqual(("1.1", "1.1"), src.get_latest_version("foo", "1.0"))

    def test_latest_version_skips_prereleases(self):
        src = self.make_source(["1.0", "1.1", "1.2-rc.1", "2.0beta2"])
        self.assertEqual(("1.1", "1.1"), src.get_latest_version("foo", "1.0"))

    def test_latest_version_skips_mangled_prereleases(self):
        src = self.make_source(
            ["1.0", "1.1", "1.2-rc.1"], "opts=uversionmangle=s/-rc/~rc/ "
        )
        self.assertEqual(("1.1", "1.1"), src.get_latest_version("foo", "1.0"))

    def test_latest_version_mangled_once(self):
        src = self.make_source(["2.0", "2.1"], "opts=uversionmangle=s/^/0./ ")
        self.assertEqual(("0.2.1", "0.2.1"), src.get_latest_version("foo", "0.2.0"))

    def test_latest_version_only_prereleases(self):
        src = self.make_source(["1.2-rc.1"])
        self.assertEqual((None, None), src.get_latest_version("foo", "1.0"))

    def test_latest_version_from_prerelease(self):
        src = self.make_source(["1.0", "1.1~rc1", "1.1~rc2"])
        self.assertEqual(
            ("1.1~rc2", "1.1~rc2"), src.get_latest_version("foo", "1.1~rc1")
        )


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


class UScanOutputParsingTests(TestCaseInTempDir):
    def test__xml_report_extract_upstream_version(self):
        text = b"""
<dehs>
<package>tdb</package>
<debian-uversion>1.2.8</debian-uversion>
<debian-mangled-uversion>1.2.8</debian-mangled-uversion>
<upstream-version>1.2.9</upstream-version>
<upstream-url>ftp://ftp.samba.org/pub/tdb/tdb-1.2.9.tar.gz</upstream-url>
<status>Newer version available</status>
</dehs>"""
        self.assertEqual("1.2.9", _xml_report_extract_upstream_version(text))

    def test__xml_report_extract_upstream_version_empty(self):
        self.assertIs(
            None,
            _xml_report_extract_upstream_version(
                b"<upstream-version></upstream-version>\n"
                b"<status>only older package available</status>"
            ),
        )

    def test__xml_report_extract_target_paths(self):
        text = b"""
<dehs>
<target>node-which_7.0.0+~3.0.5.orig.tar.gz</target>
<target-path>../node-which_7.0.0+~3.0.5.orig.tar.gz</target-path>
<component id="types-which">
  <component-target-path>../node-which_7.0.0+~3.0.5.orig-types-which.tar.gz</component-target-path>
</component>
</dehs>"""
        paths = [
            "../node-which_7.0.0+~3.0.5.orig.tar.gz",
            "../node-which_7.0.0+~3.0.5.orig-types-which.tar.gz",
        ]
        self.assertEqual(paths, _xml_report_extract_target_paths(text))
        self.assertEqual({"7.0.0+~3.0.5"}, _tarball_versions("node-which", paths))

    def test__tarball_versions_dfsg(self):
        self.assertEqual(
            {"8.21.0+~cs7.2.5"},
            _tarball_versions(
                "node-ajv",
                [
                    "node-ajv_8.21.0~ds+~cs7.2.5.orig.tar.xz",
                    "node-ajv_8.21.0+~cs7.2.5+ds1.orig-fast-uri.tar.xz",
                ],
            ),
        )

    def test__run_dehs_uscan_error(self):
        script = """\
#!/bin/sh
echo "Newest version of foo on remote site is 1.1" >&2
echo "uscan warn: something" >&2
echo "uscan die: It broke" >&2
exit 1
"""
        os.mkdir("bin")
        with open("bin/uscan", "w") as f:
            f.write(script)
        os.chmod("bin/uscan", 0o755)
        self.overrideEnv("PATH", os.path.abspath("bin") + ":" + os.environ["PATH"])
        e = self.assertRaises(UScanError, _run_dehs_uscan, [], ".")
        self.assertEqual("It broke", e.errors)

    def test__xml_report_extract_warnings(self):
        text = b"""
<dehs>
<package>tdb</package>
<debian-uversion>1.2.8</debian-uversion>
<debian-mangled-uversion>1.2.8</debian-mangled-uversion>
<upstream-version>1.2.9</upstream-version>
<upstream-url>ftp://ftp.samba.org/pub/tdb/tdb-1.2.9.tar.gz</upstream-url>
<status>Newer version available</status>
<warnings>this is a warning
with a newline</warnings>
</dehs>"""
        self.assertEqual(
            ["this is a warning\nwith a newline"],
            list(_xml_report_extract_warnings(text)),
        )

    def test__xml_report_extract_upstream_version_warnings(self):
        text = b"""
<dehs>
<package>tdb</package>
<warnings>uscan warning: Unable to determine current version
in debian/watch, skipping:
ftp://ftp.samba.org/pub/tdb/tdb-(.+).tar.gz</warnings>
</dehs>
"""
        self.assertIs(None, _xml_report_extract_upstream_version(text))

    def test__xml_report_extract_upstream_version_noise(self):
        text = b"""
<dehs>
blahf =>
<package>tdb</package>
<debian-uversion>1.2.8</debian-uversion>
<upstream-version>1.2.9</upstream-version>
<warnings>uscan warning: Unable to determine current version
in debian/watch, skipping:
ftp://ftp.samba.org/pub/tdb/tdb-(.+).tar.gz</warnings>
</dehs>
"""
        self.assertEqual("1.2.9", _xml_report_extract_upstream_version(text))

    def test__xml_report_extract_upstream_version_errors(self):
        text = b"""
<dehs>
blahf =>
<package>tdb</package>
<debian-uversion>1.2.8</debian-uversion>
<errors>something something signature</errors>
</dehs>
"""
        self.assertRaises(UScanError, _xml_report_extract_upstream_version, text)


class StubSource(UpstreamSource):
    """Upstream source that has one version, or fails."""

    def __init__(self, version=None, error=None, signing_key=False):
        self.version = version
        self.error = error
        self.signing_key = signing_key

    def has_signing_key(self):
        return self.signing_key

    def fetch_tarballs(self, package, version, target_dir, components=None):
        if self.error is not None:
            raise self.error
        if version != self.version:
            raise PackageVersionNotPresent(package, version, self)
        return [f"{target_dir}/{package}_{version}.orig.tar.gz"]


class UScanOrBranchSourceTests(TestCase):
    def fetch(self, uscan, branch):
        source = UScanOrBranchSource(uscan, branch)
        return source.fetch_tarballs("foo", "2.0", "dir")

    def test_uscan(self):
        branch = StubSource(error=AssertionError("branch used"))
        self.assertEqual(
            ["dir/foo_2.0.orig.tar.gz"], self.fetch(StubSource("2.0"), branch)
        )

    def test_uscan_fails(self):
        for uscan in [StubSource("1.0"), StubSource(error=UScanError("404"))]:
            self.assertEqual(
                ["dir/foo_2.0.orig.tar.gz"], self.fetch(uscan, StubSource("2.0"))
            )

    def test_not_on_branch(self):
        uscan = StubSource(error=UScanError("404"))
        self.assertRaises(UScanError, self.fetch, uscan, StubSource("1.0"))

    def test_signing_key(self):
        uscan = StubSource(error=UScanError("bad signature"), signing_key=True)
        self.assertRaises(UScanError, self.fetch, uscan, StubSource("2.0"))


class SigningKeyTests(TestCaseWithTransport):
    def has_signing_key(self, files, top_level=False):
        tree = self.make_branch_and_tree("tree")
        self.build_tree([f"tree/{name}" for name in files])
        tree.smart_add(["tree"])
        return UScanSource(tree, "", top_level).has_signing_key()

    def test_none(self):
        self.assertFalse(self.has_signing_key(["debian/", "debian/watch"]))

    def test_key(self):
        files = ["debian/", "debian/upstream/", "debian/upstream/signing-key.asc"]
        self.assertTrue(self.has_signing_key(files))

    def test_top_level(self):
        files = ["upstream/", "upstream/signing-key.asc"]
        self.assertTrue(self.has_signing_key(files, top_level=True))
