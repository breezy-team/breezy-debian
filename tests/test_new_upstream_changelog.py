#    test_new_upstream_changelog.py -- Tests for changelogs of new upstream versions
#    Copyright (C) 2026 Jelmer Vernooĳ <jelmer@debian.org>
#
#    This file is part of breezy-debian.
#
#    breezy-debian is free software; you can redistribute it and/or modify
#    it under the terms of the GNU General Public License as published by
#    the Free Software Foundation; either version 2 of the License, or
#    (at your option) any later version.
#
#    breezy-debian is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU General Public License for more details.
#
#    You should have received a copy of the GNU General Public License
#    along with breezy-debian; if not, write to the Free Software
#    Foundation, Inc., 51 Franklin St, Fifth Floor, Boston, MA  02110-1301  USA
#

"""Tests for the changelog entries that are added for new upstream versions."""

import tarfile

from debian.changelog import Changelog

from . import BuilddebTestCase, ModuleAvailableFeature
from .. import new_upstream

RELEASED = """\
foo (1.0-1) unstable; urgency=medium

  * Release.

 -- Joe Example <joe@example.com>  Mon, 01 Jan 2024 00:00:00 +0000
"""


class GeneratedChangelogTests(BuilddebTestCase):
    def setUp(self):
        super().setUp()
        self.requireFeature(ModuleAvailableFeature("gbp.scripts.dch"))
        self.overrideEnv("DEBFULLNAME", "Joe Example")
        self.overrideEnv("DEBEMAIL", "joe@example.com")
        # This accesses the network
        self.overrideAttr(
            new_upstream,
            "get_upstream_branch_location",
            lambda *args, **kwargs: (None, None),
        )
        self.tree = self.make_branch_and_tree("foo", format="git")
        self.build_tree_contents([("foo/README", b"1.0\n")])
        self.tree.add(["README"])
        self.tree.branch.tags.set_tag("upstream/1.0", self.tree.commit("Import 1.0"))
        self.build_tree_contents(
            [
                ("foo/debian/",),
                (
                    "foo/debian/control",
                    b"Source: foo\n\nPackage: foo\nArchitecture: all\n",
                ),
                ("foo/debian/changelog", RELEASED.encode()),
                ("foo/debian/source/",),
                ("foo/debian/source/format", b"3.0 (quilt)\n"),
            ]
        )
        self.tree.smart_add([self.tree.basedir])
        self.tree.commit("Release 1.0-1")
        self.build_tree(["foo-1.1/", "foo-1.1/README"])
        with tarfile.open("foo-1.1.tar.gz", "w:gz") as f:
            f.add("foo-1.1")

    def merge(self, update_changelog):
        with self.tree.lock_write():
            new_upstream.merge_upstream(
                self.tree,
                location=self.test_dir + "/foo-1.1.tar.gz",
                update_changelog=update_changelog,
            )
        text = self.tree.get_file_text("debian/changelog").decode()
        self.assertTrue(text.endswith("\n" + RELEASED), text)
        return [
            (str(block.version), [line for line in block.changes() if line])
            for block in Changelog(text)
        ][:-1]

    def test_undocumented_commits(self):
        self.build_tree(["foo/debian/install"])
        self.tree.add(["debian/install"])
        self.tree.commit(
            "Install more files", committer="Joe Example <joe@example.com>"
        )
        self.assertEqual(
            [("1.1-1", ["  * Install more files", "  * New upstream release."])],
            self.merge(update_changelog=False),
        )

    def test_no_undocumented_commits(self):
        self.assertEqual(
            [("1.1-1", ["  * New upstream release."])],
            self.merge(update_changelog=False),
        )

    def test_update_changelog(self):
        self.build_tree(["foo/debian/install"])
        self.tree.add(["debian/install"])
        self.tree.commit(
            "Install more files", committer="Joe Example <joe@example.com>"
        )
        self.assertEqual(
            [("1.1-1", ["  * New upstream release."])],
            self.merge(update_changelog=True),
        )
