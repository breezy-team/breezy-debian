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

import os
import shutil
from functools import partial

from ....tests import TestCaseWithTransport
from ....tests.features import ExecutableFeature
from ..patch_merge import PatchMerger
from ..quilt_refresh import (
    QuiltPatchPortFailure,
    old_patches,
    refresh_patches,
    refresh_quilt_patches,
)
from ..upstream import MissingUpstreamTarball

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

# Upstream changed a line between the two that the patch changes.
LINES = "1\n2\n3\n4\n5\n6\n7\n"
NEW_LINES = LINES.replace("4", "four")
LINES_PATCH = """\
--- a/lines
+++ b/lines
@@ -1,7 +1,7 @@
 1
-2
+two
 3
 4
 5
-6
+six
 7
"""
PORTED_PATCH = LINES_PATCH.replace(" 4\n", " four\n")
PORTED_CHANGELOG = CHANGELOG.replace(
    "release.\n",
    "release.\n  * Port patch fix.patch to the new upstream version.\n",
)


class RefreshQuiltPatchesTests(TestCaseWithTransport):
    def setUp(self):
        super().setUp()
        self.requireFeature(quilt_feature)
        self.overrideEnv("DEBFULLNAME", "Joe Example")
        self.overrideEnv("DEBEMAIL", "joe@example.com")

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
            refresh_quilt_patches(
                tree, tree.basis_tree(), committer="Joe Example <joe@example.com>"
            )
        self.assertFalse(tree.has_filename("debian/patches"))
        with tree.lock_read():
            self.assertEqual([], list(tree.iter_changes(tree.basis_tree())))

    def test_drop_only_patch_git(self):
        tree = self.make_tree({"fix.patch": PATCH}, format="git")
        with tree.lock_write():
            refresh_quilt_patches(
                tree, tree.basis_tree(), committer="Joe Example <joe@example.com>"
            )
        self.assertFalse(tree.has_filename("debian/patches"))
        with tree.lock_read():
            self.assertEqual([], list(tree.iter_changes(tree.basis_tree())))

    def test_drop_one_patch(self):
        tree = self.make_tree({"fix.patch": PATCH, "other.patch": OTHER_PATCH})
        with tree.lock_write():
            refresh_quilt_patches(
                tree, tree.basis_tree(), committer="Joe Example <joe@example.com>"
            )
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
                QuiltPatchPortFailure,
                refresh_quilt_patches,
                tree,
                tree.basis_tree(),
                committer="Joe Example <joe@example.com>",
            )
        self.assertEqual(
            "Unable to port patch fix.patch: does not apply to the old version either",
            str(e),
        )
        self.assertEqual(revid, tree.last_revision())
        self.assertFileEqual(REMOVE_DEPENDENCY_PATCH, "debian/patches/fix.patch")

    def port_with_old_tree(self, **kwargs):
        tree = self.make_tree({"fix.patch": LINES_PATCH})
        self.build_tree_contents([("lines", LINES)])
        tree.smart_add(["."])
        old_revid = tree.commit("Old.", committer="Joe Example <joe@example.com>")
        self.build_tree_contents([("lines", NEW_LINES)])
        tree.commit("New.", committer="Joe Example <joe@example.com>")
        with tree.lock_write():
            refresh_quilt_patches(
                tree,
                committer="Joe Example <joe@example.com>",
                old_tree=tree.branch.repository.revision_tree(old_revid),
                **kwargs,
            )
        with tree.lock_read():
            self.assertEqual([], list(tree.iter_changes(tree.basis_tree())))
        self.assertEqual(
            "Port patch fix.patch to the new upstream version.",
            tree.branch.repository.get_revision(tree.last_revision()).message,
        )

    def test_port_with_old_tree(self):
        self.port_with_old_tree()
        self.assertFileEqual(NEW_LINES, "lines")
        with open("debian/patches/fix.patch") as f:
            self.assertEqual(PORTED_PATCH.splitlines()[2:], f.read().splitlines()[4:])
        self.assertFileEqual(PORTED_CHANGELOG, "debian/changelog")

    def test_subpath(self):
        tree = self.make_branch_and_tree(".")
        self.build_tree_contents(
            [
                ("sub/",),
                ("sub/a", "old\n"),
                ("sub/b", "b\n"),
                ("sub/lines", LINES),
                ("sub/debian/",),
                ("sub/debian/changelog", CHANGELOG),
                ("sub/debian/patches/",),
                (
                    "sub/debian/patches/series",
                    "port.patch\ngone.patch\napplies.patch\n",
                ),
                ("sub/debian/patches/port.patch", LINES_PATCH),
                ("sub/debian/patches/gone.patch", OTHER_PATCH),
                ("sub/debian/patches/applies.patch", PATCH),
            ]
        )
        tree.smart_add(["."])
        old_revid = tree.commit("Old.", committer="Joe Example <joe@example.com>")
        self.build_tree_contents([("sub/lines", NEW_LINES)])
        tree.remove(["sub/b"], keep_files=False, force=True)
        tree.commit("New.", committer="Joe Example <joe@example.com>")
        with tree.lock_write():
            refresh_quilt_patches(
                tree,
                committer="Joe Example <joe@example.com>",
                old_tree=tree.branch.repository.revision_tree(old_revid),
                subpath="sub",
            )
        with tree.lock_read():
            self.assertEqual([], list(tree.iter_changes(tree.basis_tree())))
        self.assertFileEqual("port.patch\napplies.patch\n", "sub/debian/patches/series")
        self.assertFileEqual(NEW_LINES, "sub/lines")
        self.assertFileEqual(
            CHANGELOG.replace(
                "release.\n",
                "release.\n"
                "  * Port patch port.patch to the new upstream version.\n"
                "  * Drop patch gone.patch, no longer needed.\n",
            ),
            "sub/debian/changelog",
        )

    def test_port_without_changelog_update(self):
        self.port_with_old_tree(update_changelog=False)
        self.assertFileEqual(CHANGELOG, "debian/changelog")

    def test_file_is_gone(self):
        tree = self.make_tree({"fix.patch": OTHER_PATCH, "other.patch": PATCH})
        self.build_tree_contents([("a", "old\n")])
        old_revid = tree.commit("Old.", committer="Joe Example <joe@example.com>")
        tree.remove(["b"], keep_files=False, force=True)
        tree.commit("New.", committer="Joe Example <joe@example.com>")
        with tree.lock_write():
            refresh_quilt_patches(
                tree,
                committer="Joe Example <joe@example.com>",
                old_tree=tree.branch.repository.revision_tree(old_revid),
            )
        self.assertFileEqual("other.patch\n", "debian/patches/series")
        self.assertFileEqual(
            CHANGELOG.replace(
                "release.\n", "release.\n  * Drop patch fix.patch, no longer needed.\n"
            ),
            "debian/changelog",
        )

    def test_refresh_patches_without_source(self):
        tree = self.make_tree(
            {
                "present.patch": PATCH,
                "gone.patch": OTHER_PATCH,
                "port.patch": LINES_PATCH,
            }
        )
        self.build_tree_contents(
            [
                ("old/",),
                ("old/a", "old\n"),
                ("old/b", "b\n"),
                ("old/lines", LINES),
                ("new/",),
                ("new/a", "new\n"),
                ("new/lines", NEW_LINES),
            ]
        )
        with PatchMerger(partial(shutil.copytree, "old"), old_patches(tree)) as m:
            changes = refresh_patches("debian/patches", os.path.abspath("new"), m)
        self.assertEqual(
            {
                "present.patch": "Drop patch present.patch, present upstream.",
                "gone.patch": "Drop patch gone.patch, no longer needed.",
                "port.patch": "Port patch port.patch to the new upstream version.",
            },
            changes,
        )
        self.assertEqual(["port.patch", "series"], sorted(os.listdir("debian/patches")))
        self.assertFileEqual("port.patch\n", "debian/patches/series")
        self.assertFileEqual(PORTED_PATCH, "debian/patches/port.patch")

    def test_refresh_patches_applied_upstream(self):
        tree = self.make_tree({"applied.patch": PATCH, "applies.patch": OTHER_PATCH})
        self.build_tree_contents(
            [
                ("old/",),
                ("old/a", "old\n"),
                ("old/b", "b\n"),
                ("new/",),
                ("new/a", "newer\n"),
                ("new/b", "b\n"),
            ]
        )
        with PatchMerger(partial(shutil.copytree, "old"), old_patches(tree)) as m:
            changes = refresh_patches(
                "debian/patches", os.path.abspath("new"), m, lambda patch: True
            )
        self.assertEqual(
            {"applied.patch": "Drop patch applied.patch, applied upstream."}, changes
        )
        self.assertFileEqual("applies.patch\n", "debian/patches/series")

    def test_old_version_is_gone(self):
        tree = self.make_tree({"port.patch": LINES_PATCH})
        self.build_tree_contents([("new/",), ("new/lines", NEW_LINES)])

        def unpack_old(directory):
            raise MissingUpstreamTarball("blah", "0.1")

        with PatchMerger(unpack_old, old_patches(tree)) as m:
            e = self.assertRaises(
                QuiltPatchPortFailure,
                refresh_patches,
                "debian/patches",
                os.path.abspath("new"),
                m,
            )
        self.assertEqual("port.patch", e.patch_name)
        self.assertEqual(
            "Unable to find the needed upstream tarball for package blah, version 0.1.",
            e.reason,
        )
