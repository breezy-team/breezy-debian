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

import tempfile

from ....transport import NoSuchFile
from ....tests import (
    TestCase,
    TestCaseWithTransport,
)
from ..upstream import PackageVersionNotPresent, UpstreamSource
from ..upstream.uscan import (
    UScanOrBranchSource,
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
