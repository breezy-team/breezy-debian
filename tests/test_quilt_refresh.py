#    test_quilt_refresh.py -- Tests for refreshing quilt patches
#    Copyright (C) 2026 Jelmer Vernooĳ <jelmer@jelmer.uk>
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

from ....tests import TestCaseWithTransport
from ....tests.features import ExecutableFeature
from ..quilt_refresh import QuiltPatchDoesNotApply, refresh_quilt_patches

quilt_feature = ExecutableFeature("quilt")

CHANGELOG = """\
blah (1.1-1) UNRELEASED; urgency=medium

  * New upstream release.

 -- Joe Example <joe@example.com>  Mon, 02 Sep 2019 00:23:11 +0000
"""

PATCH = """\
--- a/a
+++ b/a
@@ -1 +1 @@
-old
+new
"""

OTHER_PATCH = """\
--- a/b
+++ b/b
@@ -1 +1 @@
-b
+c
"""

# Can be reverse-applied to DEPENDENCY, but only if quilt ignores the context.
REMOVE_DEPENDENCY_PATCH = """\
--- a/deps
+++ b/deps
@@ -3,4 +3,2 @@
 
-[dependencies.foo]
-version = "6"
 
"""

DEPENDENCY = """\
[dependencies.bar]
version = "1"

[dependencies.foo]
version = "7"

[dependencies.blah]
version = "1"
"""


class RefreshQuiltPatchesTests(TestCaseWithTransport):
    def setUp(self):
        super().setUp()
        self.requireFeature(quilt_feature)

    def make_tree(self, patches, format=None):
        tree = self.make_branch_and_tree(".", format=format)
        files = [
            ("a", "new\n"),
            ("b", "b\n"),
            ("debian/",),
            ("debian/changelog", CHANGELOG),
            ("debian/patches/",),
            ("debian/patches/series", "".join(f"{name}\n" for name in patches)),
        ]
        files.extend(
            (f"debian/patches/{name}", contents) for name, contents in patches.items()
        )
        self.build_tree_contents(files)
        tree.smart_add(["."])
        tree.commit("Initial commit.", committer="Joe Example <joe@example.com>")
        return tree

    def test_drop_only_patch(self):
        tree = self.make_tree({"fix.patch": PATCH})
        with tree.lock_write():
            refresh_quilt_patches(tree, committer="Joe Example <joe@example.com>")
        self.assertFalse(tree.has_filename("debian/patches"))
        with tree.lock_read():
            self.assertEqual([], list(tree.iter_changes(tree.basis_tree())))

    def test_drop_only_patch_git(self):
        tree = self.make_tree({"fix.patch": PATCH}, format="git")
        with tree.lock_write():
            refresh_quilt_patches(tree, committer="Joe Example <joe@example.com>")
        self.assertFalse(tree.has_filename("debian/patches"))
        with tree.lock_read():
            self.assertEqual([], list(tree.iter_changes(tree.basis_tree())))

    def test_drop_one_patch(self):
        tree = self.make_tree({"fix.patch": PATCH, "other.patch": OTHER_PATCH})
        with tree.lock_write():
            refresh_quilt_patches(tree, committer="Joe Example <joe@example.com>")
        self.assertFileEqual("other.patch\n", "debian/patches/series")
        self.assertFalse(tree.has_filename("debian/patches/fix.patch"))

    def test_subpath(self):
        self.overrideEnv("DEBFULLNAME", "Joe Example")
        self.overrideEnv("DEBEMAIL", "joe@example.com")
        tree = self.make_branch_and_tree(".")
        self.build_tree_contents(
            [
                ("sub/",),
                ("sub/a", "new\n"),
                ("sub/b", "b\n"),
                ("sub/debian/",),
                ("sub/debian/changelog", CHANGELOG),
                ("sub/debian/patches/",),
                ("sub/debian/patches/series", "fix.patch\nother.patch\n"),
                ("sub/debian/patches/fix.patch", PATCH),
                ("sub/debian/patches/other.patch", OTHER_PATCH),
            ]
        )
        tree.smart_add(["."])
        tree.commit("Initial commit.", committer="Joe Example <joe@example.com>")
        with tree.lock_write():
            refresh_quilt_patches(
                tree, committer="Joe Example <joe@example.com>", subpath="sub"
            )
        with tree.lock_read():
            self.assertEqual([], list(tree.iter_changes(tree.basis_tree())))
        self.assertFileEqual("other.patch\n", "sub/debian/patches/series")
        self.assertFalse(tree.has_filename("sub/debian/patches/fix.patch"))
        self.assertFileEqual("b\n", "sub/b")
        self.assertFileEqual(
            CHANGELOG.replace(
                "release.\n",
                "release.\n  * Drop patch fix.patch, present upstream.\n",
            ),
            "sub/debian/changelog",
        )

    def test_reverse_applies_with_fuzz(self):
        tree = self.make_tree({"fix.patch": REMOVE_DEPENDENCY_PATCH})
        self.build_tree_contents([("deps", DEPENDENCY)])
        tree.smart_add(["."])
        revid = tree.commit("Add deps.", committer="Joe Example <joe@example.com>")
        with tree.lock_write():
            e = self.assertRaises(
                QuiltPatchDoesNotApply,
                refresh_quilt_patches,
                tree,
                committer="Joe Example <joe@example.com>",
            )
        self.assertEqual("fix.patch", e.patch_name)
        self.assertEqual(revid, tree.last_revision())
        self.assertFileEqual(REMOVE_DEPENDENCY_PATCH, "debian/patches/fix.patch")
