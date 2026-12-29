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

from ....tests import TestCase, TestCaseInTempDir
from ....tests.features import ExecutableFeature, ModuleAvailableFeature
from ..patch_merge import (
    PatchMergeConflict,
    PatchMerger,
    TomlConflict,
    merge_toml,
    patched_paths,
    read_file,
)

patch_feature = ExecutableFeature("patch")
tomlkit_feature = ModuleAvailableFeature("tomlkit")

BASE = b"""\
# A comment

[package]
name = "foo"

[[bench]]
name = "bench"
harness = false

[dependencies.bar]
version = "1.2"

[dependencies.blah]
version = "0.4.1"
features = [
    "a",
    "b",
]

[dev-dependencies.criterion]
version = "0.5"

[features]
default = ["std"]
"""


class MergeTomlTests(TestCase):
    _test_needs_features = [tomlkit_feature]

    def assertMerged(self, expected, patched, ours):
        self.assertEqual(expected.decode(), merge_toml(BASE, patched, ours).decode())

    def test_remove_changed_table(self):
        criterion = b'[dev-dependencies.criterion]\nversion = "0.5"\n\n'
        self.assertMerged(
            BASE.replace(criterion, b""),
            BASE.replace(criterion, b""),
            BASE.replace(b'"0.5"', b'"0.8"'),
        )

    def test_commented_out(self):
        criterion = b'[dev-dependencies.criterion]\nversion = "0.5"\n'
        self.assertMerged(
            BASE.replace(criterion + b"\n", b""),
            BASE.replace(criterion, b'#[dev-dependencies.criterion]\n#version = "0.5"'),
            BASE.replace(b'"0.5"', b'"0.8"'),
        )

    def test_remove_array_table(self):
        bench = b'[[bench]]\nname = "bench"\nharness = false\n\n'
        ours = BASE.replace(b"harness = false", b'harness = false\npath = "b.rs"')
        self.assertMerged(BASE.replace(bench, b""), BASE.replace(bench, b""), ours)

    def test_relax_requirement(self):
        self.assertMerged(
            BASE.replace(b'"0.4.1"', b'">= 0.3, < 0.5"'),
            BASE.replace(b'"0.4.1"', b'">= 0.3, < 0.5"'),
            BASE.replace(b'"0.4.1"', b'"0.4.7"'),
        )

    def test_requirement_too_old(self):
        self.assertRaises(
            TomlConflict,
            merge_toml,
            BASE,
            BASE.replace(b'"0.4.1"', b'">= 0.3, < 0.5"'),
            BASE.replace(b'"0.4.1"', b'"0.5.0"'),
        )

    def test_same_key(self):
        self.assertRaises(
            TomlConflict,
            merge_toml,
            BASE,
            BASE.replace(b'"foo"', b'"foo1"'),
            BASE.replace(b'"foo"', b'"foo2"'),
        )

    def test_features(self):
        self.assertMerged(
            BASE.replace(b'"b"', b'"c"').replace(b'    "a",\n', b""),
            BASE.replace(b'    "a",\n', b""),
            BASE.replace(b'"b"', b'"c"'),
        )

    def test_dependency_is_gone(self):
        ours = BASE.replace(b'[dependencies.bar]\nversion = "1.2"\n\n', b"")
        self.assertMerged(ours, BASE.replace(b'"1.2"', b'"1"'), ours)

    def test_invalid(self):
        self.assertRaises(TomlConflict, merge_toml, BASE, BASE + b"x", b"[[")

    def test_python_requirements(self):
        base = b'[project]\ndependencies = ["a>=1", "b"]\n'
        self.assertEqual(
            b'[project]\ndependencies = ["b"]\n',
            merge_toml(
                base,
                base.replace(b'"a>=1", ', b""),
                base.replace(b"a>=1", b"a>=2"),
            ),
        )
        self.assertRaises(
            TomlConflict,
            merge_toml,
            base,
            base.replace(b"a>=1", b"a"),
            base.replace(b"a>=1", b"a>=2"),
        )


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
            + [("new/" + path, contents) for path, contents in files.items()]
        )
        with PatchMerger(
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
