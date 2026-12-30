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

from ....merge import ConfigurableFileMerger, Merger
from ....tests import TestCase, TestCaseWithTransport
from ....tests.features import ExecutableFeature
from ..patch_merge import (
    PatchMergeConflict,
    PatchMerger,
    patched_paths,
    read_file,
)

patch_feature = ExecutableFeature("patch")


class PatchedPathsTests(TestCase):
    def test_paths(self):
        self.assertEqual(
            ["changed", "dir/new", "old"],
            patched_paths(
                b"--- a/changed\t2026-01-01\n+++ b/changed\t2026-01-02\n"
                b"--- /dev/null\n+++ b/dir/new\n"
                b"--- a/old\n+++ /dev/null\n"
            ),
        )


class PatchMergerTests(TestCaseWithTransport):
    _test_needs_features = [patch_feature]

    header = b"Description: A change\n\n"

    def merge(self, patch, files, name="a.patch", patches=None):
        os.makedirs("old", exist_ok=True)
        self.build_tree_contents(
            [
                ("old/file", "1\n2\n3\n4\n5\n6\n7\n8\n9\n"),
                ("new/",),
            ]
            + [("new/" + path, contents) for path, contents in files.items()]
        )
        tree = self.make_branch_and_tree("packaging")
        with PatchMerger(
            tree,
            lambda path: read_file("old", path),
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

    def use_merger(self, status, lines):
        class FileMerger(ConfigurableFileMerger):
            name_prefix = "test"
            default_files = ["file"]

            def merge_text(self, params):
                self.sides = (params.base_lines, params.this_lines, params.other_lines)
                mergers.append(self)
                return status, lines

        mergers = []
        Merger.hooks.install_named_hook("merge_file_content", FileMerger, "test")
        return mergers

    def test_file_merger(self):
        mergers = self.use_merger("success", [b"cinq\n", b"five\n"])
        self.assertEqual(
            self.header + b"--- a/file\n+++ b/file\n@@ -1 +1,2 @@\n cinq\n+five\n",
            self.merge(self.PATCH, {"file": "cinq\n"}),
        )
        base = [b"%d\n" % i for i in range(1, 10)]
        self.assertEqual(
            [(base, [b"cinq\n"], base[:4] + [b"five\n"] + base[5:])],
            [merger.sides for merger in mergers],
        )

    def test_file_merger_conflict(self):
        self.use_merger("conflicted", [b"<<<<<<<\n"])
        self.assertRaises(
            PatchMergeConflict, self.merge, self.PATCH, {"file": "cinq\n"}
        )

    def test_present(self):
        self.assertIs(None, self.merge(self.PATCH, {"file": "4\nfive\n6\n7\n8\n9\n"}))

    def test_gone(self):
        self.assertIs(None, self.merge(self.PATCH, {"other": "contents\n"}))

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
