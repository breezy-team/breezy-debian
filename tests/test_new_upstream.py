#    test_new_upstream.py -- Tests for deb-new-upstream.
#    Copyright (C) 2026 Jelmer Vernooĳ <jelmer@jelmer.uk>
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
#    Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301  USA
#

import os

from debian.changelog import Changelog

from ....tests import TestCaseWithTransport
from ....tests.features import ExecutableFeature
from .. import new_upstream

quilt_feature = ExecutableFeature("quilt")

CHANGELOG = b"""\
rust-foo (0.1.0-1) unstable; urgency=medium

  * Initial release.

 -- Joe Example <joe@example.com>  Thu, 24 Dec 2026 12:00:00 +0000
"""


class PackagingOnlyTests(TestCaseWithTransport):
    def refresh_patches(self, **kwargs):
        self.requireFeature(quilt_feature)
        self.overrideEnv("DEBFULLNAME", "Joe Example")
        self.overrideEnv("DEBEMAIL", "joe@example.com")
        tree = self.make_branch_and_tree(".")
        patch = "--- a/%s\n+++ b/%s\n@@ -1 +1 @@\n-old\n+new\n"
        self.build_tree_contents(
            [
                ("debian/",),
                ("debian/changelog", CHANGELOG),
                ("debian/patches/",),
                ("debian/patches/series", "gone.patch\nkeep.patch\n"),
                ("debian/patches/gone.patch", patch % ("gone", "gone")),
                ("debian/patches/keep.patch", patch % ("keep", "keep")),
            ]
        )
        tree.smart_add(["."])
        tree.commit("Add packaging")
        sources = {"0.1.0": ["gone", "keep"], "0.2.0": ["keep"]}

        def unpack_upstream(tree, subpath, package, version, directory):
            os.mkdir(directory)
            for name in sources[version]:
                with open(os.path.join(directory, name), "w") as f:
                    f.write("old\n")

        self.overrideAttr(new_upstream, "unpack_upstream", unpack_upstream)
        new_upstream.refresh_packaging_only_patches(
            tree,
            "",
            "0.1.0",
            "0.2.0",
            committer="Joe Example <joe@example.com>",
            **kwargs,
        )
        self.assertFalse(tree.has_changes())
        self.assertFileEqual("keep.patch\n", "debian/patches/series")
        self.assertFalse(tree.basis_tree().has_filename("debian/patches/gone.patch"))
        self.assertEqual(
            "Refresh patches.\n\n* Drop patch gone.patch, no longer needed.\n",
            tree.branch.repository.get_revision(tree.last_revision()).message,
        )

    def test_refresh_patches(self):
        self.refresh_patches()
        with open("debian/changelog") as f:
            self.assertIn(
                "  * Drop patch gone.patch, no longer needed.",
                list(Changelog(f)[0].changes()),
            )

    def test_refresh_patches_without_changelog_update(self):
        self.refresh_patches(update_changelog=False)
        self.assertFileEqual(CHANGELOG, "debian/changelog")
