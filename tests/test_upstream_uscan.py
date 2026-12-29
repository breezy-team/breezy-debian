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

import os
import subprocess
import tempfile

from ....transport import NoSuchFile
from ....tests import (
    TestCase,
    TestCaseWithTransport,
)
from ....tests.features import ExecutableFeature
from ..upstream.uscan import (
    UScanSource,
    UScanError,
    _xml_report_extract_upstream_version,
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


class UScanOutputParsingTests(TestCase):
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
