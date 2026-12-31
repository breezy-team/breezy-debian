#    test_patch_merge.py -- Tests for porting patches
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

from ....merge import Merger, PerFileMerger
from ....tests import TestCaseInTempDir
from ....tests.features import ExecutableFeature
from ..patch_merge import (
    PatchMergeConflict,
    PatchMerger,
)

patch_feature = ExecutableFeature("patch")


class PatchMergerTests(TestCaseInTempDir):
    _test_needs_features = [patch_feature]

    header = b"Description: A change\n\n"

    def merge(self, patch, files, name="a.patch", patches=None):
        os.makedirs("old", exist_ok=True)
        self.build_tree_contents(
            [
                ("old/file", "1\n2\n3\n4\n5\n6\n7\n8\n9\n"),
                ("new/",),
            ]
            + [
                ("new/" + path, contents) if contents is not None else ("new/" + path,)
                for path, contents in files.items()
            ]
        )
        with PatchMerger(
            partial(shutil.copytree, "old"),
            iter(patches or [("a.patch", self.header + patch)]),
        ) as merger:
            return merger.merge(name, os.path.abspath("new"))

    PATCH = b"--- a/file\n+++ b/file\n@@ -4,3 +4,3 @@\n 4\n-5\n+five\n 6\n"

    def test_changed_context(self):
        self.assertEqual(
            self.header
            + b"--- a/file\n+++ b/file\n"
            + b"@@ -2,7 +2,7 @@\n 2\n three\n 4\n-5\n+five\n 6\n seven\n 8\n",
            self.merge(self.PATCH, {"file": "1\n2\nthree\n4\n5\n6\nseven\n8\n9\n"}),
        )

    def test_conflict(self):
        self.assertRaises(
            PatchMergeConflict,
            self.merge,
            self.PATCH,
            {"file": "1\n2\n3\n4\ncinq\n6\n"},
        )

    def test_present(self):
        self.assertIs(None, self.merge(self.PATCH, {"file": "4\nfive\n6\n7\n8\n9\n"}))

    def test_present_with_other_changes(self):
        self.assertIs(
            None, self.merge(self.PATCH, {"file": "4\nfive\nfive and a half\n6\n"})
        )

    def test_partly_present(self):
        patch = (
            b"--- a/file\n+++ b/file\n@@ -1,9 +1,9 @@\n"
            b" 1\n-2\n+two\n 3\n 4\n 5\n 6\n 7\n-8\n+eight\n 9\n"
        )
        self.assertEqual(
            self.header
            + b"--- a/file\n+++ b/file\n"
            + b"@@ -6,5 +6,5 @@\n 5\n 6\n 7\n-8\n+eight\n 9\n",
            self.merge(
                patch, {"file": "1\ntwo\ntwo and a half\n3\n4\n5\n6\n7\n8\n9\n"}
            ),
        )

    def test_some_lines_missing(self):
        patch = b"--- a/file\n+++ b/file\n@@ -4,3 +4,4 @@\n 4\n-5\n+five\n+fix\n 6\n"
        for contents in [
            # Only one of the added lines
            "3\n4\nfive\nother\n6\n7\n",
            # The other one is somewhere else
            "fix\n3\n4\nfive\nother\n6\n7\n",
            # The line that the patch removes is still there
            "3\n4\n5\nfive\nfix\n6\n7\n",
        ]:
            e = self.assertRaises(
                PatchMergeConflict, self.merge, patch, {"file": contents}
            )
            self.assertEqual("file: conflicting changes", str(e))
            shutil.rmtree("old")
            shutil.rmtree("new")

    def test_removed_line_was_replaced(self):
        patch = b"--- a/file\n+++ b/file\n@@ -4,3 +4,2 @@\n 4\n-5\n 6\n"
        e = self.assertRaises(
            PatchMergeConflict, self.merge, patch, {"file": "3\n4\ncinq\n6\n7\n"}
        )
        self.assertEqual("file: conflicting changes", str(e))

    def test_gone(self):
        self.assertIs(None, self.merge(self.PATCH, {"other": "contents\n"}))

    def test_renamed(self):
        self.assertEqual(
            self.header
            + b"--- a/dir/file.txt\n+++ b/dir/file.txt\n"
            + b"@@ -2,7 +2,7 @@\n 2\n 3\n 4\n-5\n+five\n 6\n 7\n 8\n",
            self.merge(
                self.PATCH,
                {"dir/": None, "dir/file.txt": "1\n2\n3\n4\n5\n6\n7\n8\nnine\n"},
            ),
        )

    def test_debian_directory(self):
        patch = b"--- a/debian/x\n+++ b/debian/x\n@@ -1 +1 @@\n-1\n+one\n"
        self.build_tree_contents([("old/",), ("old/debian/",), ("old/debian/x", "1\n")])
        self.assertEqual(
            self.header + patch,
            self.merge(patch, {"debian/": None, "debian/x": "1\n"}),
        )

    def test_file_merger(self):
        class OtherMerger(PerFileMerger):
            def merge_contents(self, params):
                return "success", params.other_lines

        Merger.hooks.install_named_hook("merge_file_content", OtherMerger, "other")
        self.assertEqual(
            self.header
            + b"--- a/file\n+++ b/file\n@@ -2,7 +2,7 @@\n"
            + b" 2\n 3\n 4\n-cinq\n+five\n 6\n 7\n 8\n",
            self.merge(self.PATCH, {"file": "1\n2\n3\n4\ncinq\n6\n7\n8\n9\n"}),
        )

    ADD_PATCH = b"--- /dev/null\n+++ b/new\n@@ -0,0 +1 @@\n+new\n"

    def test_add_file(self):
        self.assertEqual(
            self.header + self.ADD_PATCH, self.merge(self.ADD_PATCH, {"file": "1\n"})
        )

    def test_add_present_file(self):
        self.assertIs(None, self.merge(self.ADD_PATCH, {"file": "1\n", "new": "new\n"}))

    def test_add_different_file(self):
        e = self.assertRaises(
            PatchMergeConflict, self.merge, self.ADD_PATCH, {"new": "other\n"}
        )
        self.assertEqual("new: conflicting changes", str(e))

    def test_add_copy_that_upstream_changed(self):
        source = "".join(f"line {i}\n" for i in range(30))
        self.build_tree_contents([("old/",), ("old/source", source)])
        # Files are only seen as a copy if the original changes as well.
        patch = (
            b"--- a/source\n+++ b/source\n@@ -1 +1,2 @@\n+first\n line 0\n"
            b"--- /dev/null\n+++ b/copy\n@@ -0,0 +1,30 @@\n"
        ) + b"".join(b"+%s\n" % line for line in source.encode().splitlines())
        e = self.assertRaises(
            PatchMergeConflict,
            self.merge,
            patch,
            {"source": source, "copy": source.replace("line 5\n", "fixed\n")},
        )
        self.assertEqual("copy: conflicting changes", str(e))

    def test_moved(self):
        e = self.assertRaises(
            PatchMergeConflict, self.merge, self.PATCH, {"file.py": "contents\n"}
        )
        self.assertEqual("file: may have been moved to file.py", str(e))

    def test_setup_py_is_gone(self):
        patch = b"--- a/setup.py\n+++ b/setup.py\n@@ -1 +1 @@\n-old\n+new\n"
        self.build_tree_contents([("old/",), ("old/setup.py", "old\n")])
        e = self.assertRaises(
            PatchMergeConflict, self.merge, patch, {"pyproject.toml": "[project]\n"}
        )
        self.assertEqual("setup.py: may have been moved to pyproject.toml", str(e))

    def test_delete_changed_file(self):
        patch = (
            b"--- a/file\n+++ /dev/null\n@@ -1,9 +0,0 @@\n"
            b"-1\n-2\n-3\n-4\n-5\n-6\n-7\n-8\n-9\n"
        )
        self.assertEqual(
            self.header + b"--- a/file\n+++ /dev/null\n@@ -1 +0,0 @@\n-new\n",
            self.merge(patch, {"file": "new\n"}),
        )

    def test_does_not_apply_to_old(self):
        self.assertRaises(
            PatchMergeConflict,
            self.merge,
            self.PATCH.replace(b"-5\n", b"-x\n"),
            {"file": "1\n"},
        )

    def test_mode_change(self):
        self.assertRaises(
            PatchMergeConflict,
            self.merge,
            b"diff --git a/file b/file\nold mode 100755\nnew mode 100644\n",
            {"file": "1\n"},
        )

    def test_after_other_patch(self):
        second = b"--- a/file\n+++ b/file\n@@ -4,3 +4,3 @@\n 4\n-five\n+V\n 6\n"
        self.assertEqual(
            b"--- a/file\n+++ b/file\n@@ -1,4 +1,4 @@\n 4\n-five\n+V\n 6\n 9\n",
            self.merge(
                b"",
                {"file": "4\nfive\n6\n9\n"},
                name="b.patch",
                patches=[("a.patch", self.PATCH), ("b.patch", second)],
            ),
        )
