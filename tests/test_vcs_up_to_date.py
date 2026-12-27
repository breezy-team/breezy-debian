#    test_vcs_up_to_date.py -- Testsuite for vcs_up_to_date
#    Copyright (C) 2026 Jelmer Vernooij <jelmer@debian.org>
#
#    This file is part of bzr-builddeb.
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
#

from breezy.tests import TestCaseWithTransport
from debian.changelog import Version

from ..apt_repo import Apt
from ..vcs_up_to_date import (
    NewArchiveVersion,
    PackageMissingInArchive,
    TreeVersionNotInArchive,
    check_up_to_date,
)


class EnteredApt(Apt):
    """An apt repository that has been entered and can not be entered again."""

    def __init__(self, versions):
        self.versions = versions

    def __enter__(self):
        raise AssertionError("already entered")

    def __exit__(self, exc_tp, exc_val, exc_tb):
        raise AssertionError("not exited by the caller")

    def iter_sources(self):
        for version in self.versions:
            yield {"Package": "foo", "Version": version}


CHANGELOG_ENTRY = """\
foo ({version}) {distribution}; urgency=medium

  * A change.

 -- Joe Example <joe@example.com>  Mon, 02 Jan 2023 10:00:00 +0000
"""


class CheckUpToDateTests(TestCaseWithTransport):
    def make_tree(self, entries):
        tree = self.make_branch_and_tree(".")
        self.build_tree_contents(
            [
                ("debian/",),
                (
                    "debian/changelog",
                    "\n".join(
                        CHANGELOG_ENTRY.format(
                            version=version, distribution=distribution
                        )
                        for version, distribution in entries
                    ),
                ),
            ]
        )
        tree.add(["debian", "debian/changelog"])
        return tree

    def test_up_to_date(self):
        tree = self.make_tree([("1.1-1", "unstable"), ("1.0-1", "unstable")])
        check_up_to_date(tree, "", EnteredApt(["1.0-1", "1.1-1"]))

    def test_unreleased_on_top(self):
        tree = self.make_tree([("1.2-1", "UNRELEASED"), ("1.1-1", "unstable")])
        check_up_to_date(tree, "", EnteredApt(["1.1-1"]))

    def test_nothing_released(self):
        tree = self.make_tree([("1.0-1", "UNRELEASED")])
        check_up_to_date(tree, "", EnteredApt([]))

    def test_new_archive_version(self):
        tree = self.make_tree([("1.0-1", "unstable")])
        e = self.assertRaises(
            NewArchiveVersion,
            check_up_to_date,
            tree,
            "",
            EnteredApt(["1.0-1", "1.1-1"]),
        )
        self.assertEqual(Version("1.1-1"), e.archive_version)
        self.assertEqual(Version("1.0-1"), e.tree_version)

    def test_tree_version_not_in_archive(self):
        tree = self.make_tree([("1.1-1", "unstable"), ("1.0-1", "unstable")])
        e = self.assertRaises(
            TreeVersionNotInArchive,
            check_up_to_date,
            tree,
            "",
            EnteredApt(["1.0-1"]),
        )
        self.assertEqual(Version("1.1-1"), e.tree_version)
        self.assertEqual([Version("1.0-1")], e.archive_versions)

    def test_package_missing_in_archive(self):
        tree = self.make_tree([("1.0-1", "unstable")])
        e = self.assertRaises(
            PackageMissingInArchive, check_up_to_date, tree, "", EnteredApt([])
        )
        self.assertEqual("foo", e.package)
